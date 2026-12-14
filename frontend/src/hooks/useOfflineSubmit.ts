"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import axios from "axios";
import { useQueryClient, type QueryClient, type QueryKey } from "@tanstack/react-query";

import { useAuthStore } from "@/stores/authStore";
import {
  itemsOwnedBy,
  useOfflineQueueStore,
  type ConflictItem,
  type FailedItem,
  type QueuedKind,
} from "@/stores/offlineQueueStore";
import type { ApiError, ApiErrorCode } from "@/types/api";

/**
 * Cómo se manda una carga de un tipo dado. Reemplaza al `postByKind` y al
 * `INVALIDATE_KEYS` cableados al dominio de Véktor: el hook no conoce ningún
 * servicio; el consumidor (Fase 6) registra los suyos.
 *
 * `post` DEBE mandar `idempotencyKey` como header `Idempotency-Key`: es lo que
 * vuelve seguro reintentar el mismo item.
 */
export interface OfflinePostMeta {
  /**
   * Hora del TOQUE (ISO), fijada al tocar y idéntica en cada reintento (también
   * tras recargar). Un handler que arme `occurred_at` debe usar ESTE valor y no
   * `new Date()`: si no, la hora de la acción sería la de la sincronización.
   */
  occurredAt: string;
}

export interface OfflineHandler {
  post: (payload: unknown, idempotencyKey: string, meta?: OfflinePostMeta) => Promise<unknown>;
  invalidate?: QueryKey[];
}

export type OfflineHandlers = Record<QueuedKind, OfflineHandler>;

export interface SubmitCallbacks {
  onSuccess?: () => void; // entró al servidor (o ya estaba: idempotente)
  onQueued?: () => void; // sin conexión → encolado, se sincroniza al volver online
  onError?: () => void; // rechazo del servidor (4xx) o sin sesión: la carga NO quedó guardada
  /**
   * 409 `INVALID_TRANSITION` al mandar en línea: la acción no vale desde el
   * estado actual. Si no se pasa, se avisa por `onError`.
   */
  onConflict?: () => void;
  /**
   * Identidad de la acción (p. ej. `iniciar:<jobId>`). Un segundo toque con la
   * misma clave mientras el primero sigue pendiente o en vuelo es el mismo toque
   * repetido: no se manda ni se encola otro. Sin clave, cada toque es único.
   */
  dedupeKey?: string;
}

/**
 * Tope de intentos de un ítem cuyo handler tira un error que NO es HTTP (un
 * bug): al agotarse pasa a `failed`, visible, en vez de quedar pendiente para
 * siempre. Los 4xx permanentes no se reintentan: pasan a `failed` de una.
 */
export const MAX_FLUSH_ATTEMPTS = 5;

/**
 * Tope de fallas transitorias CONSECUTIVAS de un mismo ítem (5xx, 408, 425,
 * 429) antes de pasar a `failed` (visible, recuperable con `retryFailed`). Un
 * 5xx determinista no puede bloquear la cola para siempre. La red caída no
 * cuenta: sin señal no es culpa del ítem.
 */
export const MAX_TRANSIENT_FAILURES = 20;

/** Estados que dicen "ahora no", no "nunca": 408 timeout, 425 too early, 429 rate limit. */
const TRANSIENT_4XX = new Set([408, 425, 429]);

/**
 * Candado de flush a nivel de módulo, no por instancia: con dos componentes
 * montados (o un flush manual junto al listener `online`) dos flush en paralelo
 * mandarían el mismo ítem dos veces y gastarían dos intentos por un solo 4xx.
 */
let flushing = false;

/** Lo que aporta cada montaje: sus handlers y los avisos de sus ítems. */
interface Mounted {
  handlers: { current: OfflineHandlers };
  onItemFailed: { current: ((item: FailedItem) => void) | undefined };
  onItemConflict: { current: ((item: ConflictItem) => void) | undefined };
}

/**
 * Los handlers de TODOS los montajes. Como el candado es uno solo, el vaciado que lo toma tiene que
 * saber mandar todo lo montado: si no, saltea lo de otra pantalla y esa otra ya no corre.
 */
const mounts = new Set<Mounted>();

/** Quién manda cada tipo ahora. Los del que vacía ganan sobre los de los demás. */
function mountedByKind(own: Mounted): Map<QueuedKind, Mounted> {
  const byKind = new Map<QueuedKind, Mounted>();
  for (const mount of [...mounts, own]) {
    for (const kind of Object.keys(mount.handlers.current)) byKind.set(kind, mount);
  }
  return byKind;
}

/** Claves de acción con un POST en vuelo (anti doble toque con red lenta). */
const inflightKeys = new Set<string>();

const FLUSH_LOCK = "carwash_offline_flush";

/**
 * Un solo vaciado a la vez ENTRE pestañas: `navigator.locks` (donde exista) con
 * `ifAvailable`; dentro del lock se relee el storage para no mandar ítems que la
 * otra pestaña ya sincronizó. Sin Web Locks queda el candado de módulo.
 */
async function withFlushLock(run: () => Promise<void>): Promise<void> {
  const locks = typeof navigator !== "undefined" ? navigator.locks : undefined;
  if (!locks) return run();
  await locks.request(FLUSH_LOCK, { ifAvailable: true }, async (lock) => {
    if (!lock) return; // otra pestaña está vaciando
    try {
      await useOfflineQueueStore.persist.rehydrate();
    } catch {
      // Storage ilegible: se sigue con lo que hay en memoria.
    }
    await run();
  });
}

export type FlushErrorClass =
  "duplicate" | "conflict" | "transient" | "unauthenticated" | "permanent";

/**
 * Qué hacer con un error de flush:
 * - `duplicate`: 409 DUPLICATE_IDEMPOTENT → ya estaba guardado, éxito.
 * - `transient`: red/timeout (sin respuesta), 5xx, 408/425/429 → corta el
 *   flush, el ítem queda y no gasta intento.
 * - `unauthenticated`: 401 (su refresh ya falló en el interceptor) → corta,
 *   queda hasta que haya sesión válida del mismo usuario y tenant. También el
 *   403 `PASSWORD_CHANGE_REQUIRED`: la carga es válida, solo falta que el
 *   empleado cambie la clave (p. ej. el dueño se la reseteó mientras estaba sin
 *   señal); gastar intentos la mandaría a `failed` sin motivo.
 * - `conflict`: 409 INVALID_TRANSITION → la acción ya no vale desde el estado
 *   actual: sale de la cola sin reintento y queda en `conflicts`, visible.
 * - `permanent`: el resto de los 4xx (400, 403, 404, 409 CONFLICT, 422…) →
 *   definitivo: pasa a `failed` (visible) sin reintentar el mismo payload.
 * Un error que no es HTTP (bug del handler) se trata como transitorio: ante
 * la duda, no se pierde la carga.
 */
export function classifyFlushError(e: unknown): FlushErrorClass {
  if (isDuplicate(e)) return "duplicate";
  if (isInvalidTransition(e)) return "conflict";
  if (!axios.isAxiosError(e) || !e.response) return "transient";
  const { status } = e.response;
  if (status === 401 || isPasswordChangeRequired(e)) return "unauthenticated";
  if (status >= 500 || TRANSIENT_4XX.has(status)) return "transient";
  if (status >= 400) return "permanent";
  return "transient";
}

// Error de red real: axios sin `response` (timeout/abort/DNS/CORS/offline).
export function isNetworkError(e: unknown): boolean {
  return axios.isAxiosError(e) && !e.response;
}

/**
 * Replay idempotente: el backend ya tiene el registro → 409 con el código del
 * contrato. Se trata como ÉXITO: la carga está guardada, que es lo único que
 * le importa a quien la hizo. La forma sale de `ErrorResponse` del OpenAPI
 * (`{detail: {code}}`) y el literal está tipado contra `ErrorCode`.
 */
const DUPLICATE: ApiErrorCode = "DUPLICATE_IDEMPOTENT";

function isPasswordChangeRequired(e: unknown): boolean {
  if (!axios.isAxiosError(e) || e.response?.status !== 403) return false;
  const data = e.response.data as Partial<ApiError> | undefined;
  return data?.detail?.code === "PASSWORD_CHANGE_REQUIRED";
}

export function isInvalidTransition(e: unknown): boolean {
  if (!axios.isAxiosError(e) || e.response?.status !== 409) return false;
  const data = e.response.data as Partial<ApiError> | undefined;
  const code: ApiErrorCode = "INVALID_TRANSITION";
  return data?.detail?.code === code;
}

export function isDuplicate(e: unknown): boolean {
  if (!axios.isAxiosError(e) || e.response?.status !== 409) return false;
  const data = e.response.data as Partial<ApiError> | undefined;
  return data?.detail?.code === DUPLICATE;
}

// Mensaje legible del error para guardarlo en el item de la cola (`lastError`).
export function errorMessage(e: unknown): string {
  if (axios.isAxiosError(e)) {
    const status = e.response?.status;
    return status ? `Error ${status} del servidor` : "Sin conexión al sincronizar";
  }
  return "Error desconocido";
}

function invalidate(qc: QueryClient, handler: OfflineHandler) {
  for (const queryKey of handler.invalidate ?? []) {
    void qc.invalidateQueries({ queryKey });
  }
}

/** Dueño de la sesión actual, o `null` si no hay usuario. */
export function currentOwner(): { userId: string; tenantId: string } | null {
  const user = useAuthStore.getState().user;
  return user ? { userId: user.id, tenantId: user.tenant_id } : null;
}

/** Cargas pendientes del usuario y tenant actuales. */
export function pendingForCurrentUser() {
  return itemsOwnedBy(useOfflineQueueStore.getState().items, currentOwner());
}

/** Cargas que agotaron los intentos por 4xx permanente, del usuario actual. */
export function useFailedOfflineItems(): FailedItem[] {
  const user = useAuthStore((s) => s.user);
  const failed = useOfflineQueueStore((s) => s.failed);
  return itemsOwnedBy(failed, user ? { userId: user.id, tenantId: user.tenant_id } : null);
}

/** Acciones descartadas por `INVALID_TRANSITION`, del usuario actual. */
export function useConflictOfflineItems(): ConflictItem[] {
  const user = useAuthStore((s) => s.user);
  const conflicts = useOfflineQueueStore((s) => s.conflicts);
  return itemsOwnedBy(conflicts, user ? { userId: user.id, tenantId: user.tenant_id } : null);
}

/** Cantidad de cargas pendientes del usuario actual (para un badge). */
export function useOfflineQueueCount(): number {
  const user = useAuthStore((s) => s.user);
  return useOfflineQueueStore(
    (s) =>
      itemsOwnedBy(s.items, user ? { userId: user.id, tenantId: user.tenant_id } : null).length,
  );
}

/** Estado de conexión reactivo (SSR-safe: arranca online y se corrige al montar). */
export function useOnlineStatus(): boolean {
  const [online, setOnline] = useState(true);
  useEffect(() => {
    setOnline(navigator.onLine);
    const on = () => setOnline(true);
    const off = () => setOnline(false);
    window.addEventListener("online", on);
    window.addEventListener("offline", off);
    return () => {
      window.removeEventListener("online", on);
      window.removeEventListener("offline", off);
    };
  }, []);
  return online;
}

/** Backoff de los reintentos automáticos: 2 s, 4 s, 8 s… con tope y jitter. */
export const RETRY_BASE_MS = 2000;
export const RETRY_MAX_MS = 5 * 60_000;
/** Tras tantos reintentos programados seguidos se deja de insistir (sin bucle infinito). */
export const RETRY_MAX_SCHEDULED = 8;

let consecutiveFailures = 0;
let nextAllowedAt = 0;
let retryTimer: ReturnType<typeof setTimeout> | null = null;

function backoffDelay(failures: number): number {
  const base = Math.min(RETRY_BASE_MS * 2 ** (failures - 1), RETRY_MAX_MS);
  return Math.round(base * (1 + Math.random() * 0.2)); // jitter 0-20 %
}

/** Las acciones de un mismo job comparten lo que sigue al primer ":" de la dedupeKey. */
function targetOf(dedupeKey: string): string | null {
  const i = dedupeKey.indexOf(":");
  return i >= 0 && i < dedupeKey.length - 1 ? dedupeKey.slice(i + 1) : null;
}

/**
 * Claves reservadas cuando encolar falló (storage lleno): el reintento del
 * usuario sobre la misma acción reusa la Idempotency-Key y la hora del toque,
 * porque el servidor pudo haber guardado la primera.
 */
const reservedByDedupe = new Map<string, { id: string; occurredAt: string; at: number }>();

/** La reserva vence: un reintento tardío no hereda la clave ni la hora de un toque viejo. */
const RESERVATION_TTL_MS = 10 * 60_000;

/** Fallas transitorias HTTP consecutivas por ítem (en memoria; se reinicia al recargar). */
const transientCount = new Map<string, number>();

/** Las claves de dedupe/reserva son por dueño: otro usuario o negocio no las hereda. */
function scopedKey(owner: { userId: string; tenantId: string }, dedupeKey: string): string {
  return `${owner.userId}|${owner.tenantId}|${dedupeKey}`;
}

function getReservation(key: string): { id: string; occurredAt: string } | undefined {
  const r = reservedByDedupe.get(key);
  if (r && Date.now() - r.at > RESERVATION_TTL_MS) {
    reservedByDedupe.delete(key);
    return undefined;
  }
  return r;
}

function logStorageFailure(e: unknown) {
  // El storage falló al escribir (cuota, modo privado): la memoria ya quedó bien.
  console.warn("offlineQueue: fallo de almacenamiento", e);
}

/** Corre una escritura del store sin dejar que un storage roto aborte el vaciado. */
function safely(fn: () => void) {
  try {
    fn();
  } catch (e) {
    logStorageFailure(e);
  }
}

/**
 * Submit resiliente a cortes de internet. `submit` intenta el POST con una
 * Idempotency-Key (el id del item); si falla por red, encola y sincroniza al
 * volver online. `autoSync: true` (montado una vez por página) registra el
 * listener `online`, dispara el flush inicial y reintenta con backoff.
 */
export function useOfflineSubmit(opts: {
  handlers: OfflineHandlers;
  autoSync?: boolean;
  /** Un ítem salió de la cola por rechazos permanentes (queda en `failed`). */
  onItemFailed?: (item: FailedItem) => void;
  /** Un ítem salió de la cola por 409 `INVALID_TRANSITION` (queda en `conflicts`). */
  onItemConflict?: (item: ConflictItem) => void;
}) {
  const queryClient = useQueryClient();
  const handlersRef = useRef(opts.handlers);
  handlersRef.current = opts.handlers;
  const onItemFailedRef = useRef(opts.onItemFailed);
  onItemFailedRef.current = opts.onItemFailed;
  const onItemConflictRef = useRef(opts.onItemConflict);
  onItemConflictRef.current = opts.onItemConflict;
  const autoSyncRef = useRef(opts.autoSync);
  autoSyncRef.current = opts.autoSync;
  const mountRef = useRef<Mounted>({
    handlers: handlersRef,
    onItemFailed: onItemFailedRef,
    onItemConflict: onItemConflictRef,
  });
  // Antes que el efecto de vaciado automático: se registra primero y vacía después.
  useEffect(() => {
    const mount = mountRef.current;
    mounts.add(mount);
    return () => void mounts.delete(mount);
  }, []);
  const autoFlushRef = useRef<(fromTimer?: boolean) => Promise<void>>(async () => undefined);

  /**
   * `ran`: el vaciado realmente corrió (no lo frenó otro vaciado, un lock
   * tomado ni estar offline). `transient`: terminó por una falla transitoria.
   */
  const runFlush = useCallback(async (): Promise<{ ran: boolean; transient: boolean }> => {
    if (flushing) return { ran: false, transient: false };
    if (typeof navigator !== "undefined" && !navigator.onLine) {
      return { ran: false, transient: false };
    }
    flushing = true;
    let hadTransient = false;
    let ran = false;
    try {
      await withFlushLock(async () => {
        ran = true;
        // Los montajes del mismo render terminan de registrarse antes de leer la cola.
        await Promise.resolve();
        // Solo lo del usuario y tenant de la sesión actual (tablet compartida).
        // Se lee DENTRO del lock: la cola puede haber cambiado en otra pestaña.
        const owner = currentOwner();
        const items = pendingForCurrentUser();
        const queue = useOfflineQueueStore.getState;
        // FIFO: el orden de la cola es el orden de los toques (iniciar antes de finalizar).
        // Jobs con un ítem trabado en este vaciado: sus acciones siguientes
        // quedan detrás (nunca se adelantan), los demás jobs siguen.
        const blocked = new Set<string>();
        const blockJob = (key: string | undefined) => {
          const t = key ? targetOf(key) : null;
          if (t) blocked.add(t);
        };
        // Cada pasada usa una foto de los montajes (respeta el FIFO por job). Si mientras se
        // mandaba montó quien sabe mandar lo salteado, se hace otra pasada sobre eso.
        let remaining = items;
        let stopped = false;
        while (remaining.length > 0 && !stopped) {
          const byKind = mountedByKind(mountRef.current);
          const skipped: typeof items = [];
          for (const item of remaining) {
            const jobOfItem = item.dedupeKey ? targetOf(item.dedupeKey) : null;
            if (jobOfItem && blocked.has(jobOfItem)) continue;
            // La sesión pudo cambiar durante un POST en vuelo: la carga de A no
            // se manda con las cookies de B.
            const now = currentOwner();
            if (!owner || !now || now.userId !== owner.userId || now.tenantId !== owner.tenantId) {
              stopped = true;
              break;
            }
            const mount = byKind.get(item.kind);
            // Ninguna pantalla montada sabe mandarlo: se deja para quien sí. No se
            // descarta ni se gasta intento.
            const handler = mount?.handlers.current[item.kind];
            if (!mount || !handler) {
              skipped.push(item);
              continue;
            }
            try {
              await handler.post(item.payload, item.id, {
                occurredAt: item.occurredAt ?? item.createdAt,
              });
              if (item.dedupeKey) reservedByDedupe.delete(scopedKey(item, item.dedupeKey));
              transientCount.delete(item.id);
              safely(() => queue().remove(item.id));
              invalidate(queryClient, handler);
            } catch (e) {
              const kind = classifyFlushError(e);
              if (item.dedupeKey && kind !== "transient" && kind !== "unauthenticated") {
                reservedByDedupe.delete(scopedKey(item, item.dedupeKey));
              }
              if (kind !== "transient") transientCount.delete(item.id);
              if (kind === "duplicate") {
                safely(() => queue().remove(item.id));
                invalidate(queryClient, handler);
              } else if (kind === "conflict") {
                // La acción ya no vale desde el estado actual: no se reintenta,
                // pero tampoco se pierde el aviso (queda en `conflicts`).
                safely(() => queue().moveToConflict(item.id, errorMessage(e), 409));
                invalidate(queryClient, handler);
                const conflict = queue().conflicts.find((f) => f.id === item.id);
                if (conflict) mount.onItemConflict.current?.(conflict);
              } else if (kind === "transient" && !axios.isAxiosError(e)) {
                // Bug del handler (TypeError…): no corta a los demás, pero un ítem
                // veneno no queda "pendiente" para siempre: tras N intentos, `failed`.
                hadTransient = true;
                if (item.attempts + 1 >= MAX_FLUSH_ATTEMPTS) {
                  safely(() => queue().moveToFailed(item.id, errorMessage(e)));
                  const failed = queue().failed.find((f) => f.id === item.id);
                  if (failed) mount.onItemFailed.current?.(failed);
                } else {
                  safely(() => queue().markFailed(item.id, errorMessage(e)));
                }
                // Un bug del handler en este ítem: lo que sigue del MISMO job no se
                // manda adelantado (FIFO por job). Los demás jobs siguen.
                blockJob(item.dedupeKey);
              } else if (kind === "transient") {
                // Red caída, backend caído o sobrecargado: los ítems siguientes
                // fallarían igual. Se anota el motivo, no se gasta intento y se
                // corta; el reintento programado o el próximo `online` sigue.
                hadTransient = true;
                const n = (transientCount.get(item.id) ?? 0) + 1;
                transientCount.set(item.id, n);
                if (n >= MAX_TRANSIENT_FAILURES && axios.isAxiosError(e) && e.response) {
                  // 5xx/408/425/429 determinista: no bloquea la cola para siempre.
                  transientCount.delete(item.id);
                  const status = e.response.status;
                  safely(() => queue().moveToFailed(item.id, errorMessage(e), status));
                  const failed = queue().failed.find((f) => f.id === item.id);
                  if (failed) mount.onItemFailed.current?.(failed);
                  blockJob(item.dedupeKey);
                  continue;
                }
                safely(() => queue().noteTransient(item.id, errorMessage(e)));
                stopped = true;
                break;
              } else if (kind === "unauthenticated") {
                // El interceptor ya intentó el refresh y falló: sin sesión no
                // tiene sentido seguir. El ítem queda atado a su dueño.
                safely(() =>
                  queue().noteTransient(item.id, "Sesión vencida: se enviará al volver a entrar"),
                );
                stopped = true;
                break;
              } else {
                // 4xx permanente: reintentar el mismo payload no lo arregla.
                const status = axios.isAxiosError(e) ? e.response?.status : undefined;
                safely(() => queue().moveToFailed(item.id, errorMessage(e), status));
                const failed = queue().failed.find((f) => f.id === item.id);
                if (failed) mount.onItemFailed.current?.(failed);
              }
            }
          }
          remaining = skipped.filter((i) => mountedByKind(mountRef.current).has(i.kind));
        }
      });
    } catch (e) {
      logStorageFailure(e);
    } finally {
      flushing = false;
    }
    return { ran, transient: hadTransient };
  }, [queryClient]);

  /**
   * Vaciado automático (online, montaje, timer): respeta el backoff y lo
   * programa. El timer salta la compuerta (ya esperó lo que correspondía).
   */
  const autoFlush = useCallback(
    async (fromTimer = false) => {
      if (!fromTimer && Date.now() < nextAllowedAt) return; // ráfaga de `online`: se coalesce
      const { ran, transient } = await runFlush();
      // Otro vaciado en curso, lock tomado u offline: el backoff no se toca.
      if (!ran) return;
      if (!transient) {
        consecutiveFailures = 0;
        nextAllowedAt = 0;
        return;
      }
      consecutiveFailures += 1;
      if (consecutiveFailures > RETRY_MAX_SCHEDULED || !autoSyncRef.current) return;
      const delay = backoffDelay(consecutiveFailures);
      nextAllowedAt = Date.now() + delay;
      if (retryTimer) clearTimeout(retryTimer);
      retryTimer = setTimeout(() => {
        retryTimer = null;
        void autoFlushRef.current(true).catch(logStorageFailure);
      }, delay);
      // No retiene al proceso (tests/SSR); en el navegador `setTimeout` da un número.
      if (typeof retryTimer === "object") retryTimer.unref?.();
    },
    [runFlush],
  );
  autoFlushRef.current = autoFlush;

  /** Vaciado manual: no espera el backoff. Si falla transitoriamente, lo programa. */
  const flush = useCallback(async () => {
    nextAllowedAt = 0;
    await autoFlush();
  }, [autoFlush]);

  const submit = useCallback(
    async (kind: QueuedKind, payload: unknown, cb?: SubmitCallbacks): Promise<void> => {
      const handler = handlersRef.current[kind];
      if (!handler) throw new Error(`useOfflineSubmit: no handler registered for kind "${kind}"`);
      const owner = currentOwner();
      // Sin sesión no hay a quién atribuirle la carga si hubiera que encolarla.
      if (!owner) {
        cb?.onError?.();
        return;
      }
      const dedupeKey = cb?.dedupeKey;
      const scoped = dedupeKey ? scopedKey(owner, dedupeKey) : undefined;
      let behindPending = false;
      if (dedupeKey) {
        const pendingItems = pendingForCurrentUser();
        // Mismo toque repetido: ya está pendiente o en vuelo. No se manda otro.
        if (pendingItems.some((i) => i.dedupeKey === dedupeKey)) {
          cb?.onQueued?.();
          return;
        }
        if (scoped && inflightKeys.has(scoped)) {
          // El primer toque sigue en vuelo: este es el mismo toque repetido. Se
          // avisa como "encolado" (ya está tomado a cargo) para que la UI no
          // quede con un estado de carga colgado.
          cb?.onQueued?.();
          return;
        }
        // Otra acción del MISMO job sigue pendiente: esta va detrás (FIFO por
        // job), no se manda directo y adelantada.
        const target = targetOf(dedupeKey);
        behindPending =
          target !== null &&
          pendingItems.some((i) => i.dedupeKey && targetOf(i.dedupeKey) === target);
      }
      const reserved = scoped ? getReservation(scoped) : undefined;
      const id = reserved?.id ?? crypto.randomUUID();
      // La hora del toque se fija ACÁ, antes de cualquier intento.
      const occurredAt = reserved?.occurredAt ?? new Date().toISOString();

      const enqueue = (): boolean => {
        // Persistencia best-effort: si encolar falla (storage lleno o purgado
        // por iOS), NO se confirma como guardado → onError, el form no se
        // resetea y la carga no se pierde.
        try {
          useOfflineQueueStore.getState().enqueue({
            id,
            ...owner,
            kind,
            payload,
            createdAt: occurredAt,
            occurredAt,
            dedupeKey,
            attempts: 0,
          });
          if (scoped) reservedByDedupe.delete(scoped);
          return true;
        } catch {
          // zustand actualiza la memoria ANTES de escribir el storage: si el
          // storage tiró, el ítem quedó en la cola en memoria. Hay que sacarlo,
          // o el flush lo mandaría con esta key mientras el usuario reintenta
          // con otra, y el lavado se registraría dos veces.
          try {
            useOfflineQueueStore.getState().remove(id);
          } catch {
            // El remove también escribe el storage; la memoria ya quedó limpia.
          }
          // El reintento del usuario reusa esta clave (el servidor pudo guardarla).
          if (scoped) reservedByDedupe.set(scoped, { id, occurredAt, at: Date.now() });
          return false;
        }
      };

      if (behindPending) {
        if (enqueue()) {
          cb?.onQueued?.();
          void autoFlushRef.current().catch(logStorageFailure);
        } else {
          cb?.onError?.();
        }
        return;
      }

      if (scoped) inflightKeys.add(scoped);
      try {
        await handler.post(payload, id, { occurredAt });
        if (scoped) reservedByDedupe.delete(scoped);
        invalidate(queryClient, handler);
        cb?.onSuccess?.();
      } catch (e) {
        if (isDuplicate(e)) {
          if (scoped) reservedByDedupe.delete(scoped);
          invalidate(queryClient, handler);
          cb?.onSuccess?.();
        } else if (
          isNetworkError(e) ||
          (axios.isAxiosError(e) && classifyFlushError(e) === "transient")
        ) {
          // Red caída o backend caído/sobrecargado (5xx, 408, 425, 429): la
          // carga se encola con la misma Idempotency-Key, así que si el
          // servidor llegó a guardarla, el reintento vuelve como duplicado.
          if (enqueue()) cb?.onQueued?.();
          else cb?.onError?.();
        } else if (isInvalidTransition(e) && cb?.onConflict) {
          invalidate(queryClient, handler);
          cb.onConflict();
        } else {
          cb?.onError?.();
        }
      } finally {
        if (scoped) inflightKeys.delete(scoped);
      }
    },
    [queryClient],
  );

  useEffect(() => {
    if (!opts.autoSync) return;
    void autoFlushRef.current().catch(logStorageFailure);
    function onOnline() {
      void autoFlushRef.current().catch(logStorageFailure);
    }
    window.addEventListener("online", onOnline);
    // El `retryTimer` es de módulo y NO se cancela al desmontar: navegar dentro
    // del backoff no puede dejar la cola pendiente sin reintento.
    return () => window.removeEventListener("online", onOnline);
  }, [opts.autoSync]);

  return { submit, flush };
}
