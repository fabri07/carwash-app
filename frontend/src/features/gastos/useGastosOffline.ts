"use client";

import { useCallback, useMemo } from "react";
import { useQueryClient } from "@tanstack/react-query";

import {
  useFailedOfflineItems,
  useOfflineSubmit,
  type OfflineHandlers,
  type SubmitCallbacks,
} from "@/hooks/useOfflineSubmit";
import { cajaKeys } from "@/features/caja/queries";
import { resumenKeys } from "@/features/resumen/queries";
import { useAuthStore } from "@/stores/authStore";
import { itemsOwnedBy, useOfflineQueueStore } from "@/stores/offlineQueueStore";
import { gastosKeys } from "./queries";
import { createExpense } from "./service";
import type { ExpenseBody } from "./types";

/**
 * Solo el ALTA de un gasto va por la cola offline (F7B-CONTRATO §7): es lo que se carga en el
 * momento, en el mostrador, sin señal. Retiros, personal y pagos se hacen con señal (D7B-9).
 * El id del ítem de la cola ES la `Idempotency-Key`; un 409 duplicado cuenta como éxito.
 */
export const GASTO_ALTA = "gastos.alta";

/** Error de cada envío, por la identidad del payload (no viaja ni se guarda nada extra). */
const errors = new WeakMap<object, unknown>();

export function gastosHandlers(): OfflineHandlers {
  return {
    [GASTO_ALTA]: {
      post: async (raw, key) => {
        try {
          return await createExpense(raw as ExpenseBody, key);
        } catch (e) {
          errors.set(raw as object, e);
          throw e;
        }
      },
      invalidate: [gastosKeys.all, cajaKeys.all, resumenKeys.all],
    },
  };
}

/**
 * Se monta UNA vez en el layout `(protected)`: el flush solo corre los handlers registrados por
 * pantallas montadas, y un gasto encolado tiene que salir al volver la señal desde cualquier pantalla.
 */
export function useGastosOfflineSync(): void {
  const h = useMemo(gastosHandlers, []);
  useOfflineSubmit({ handlers: h, autoSync: true });
}

/** Los gastos de la sesión actual que siguen en la cola (`pending`) o que el servidor rechazó. */
export function useQueuedExpenses() {
  const user = useAuthStore((s) => s.user);
  const items = useOfflineQueueStore((s) => s.items);
  const owner = user ? { userId: user.id, tenantId: user.tenant_id } : null;
  const isExpense = (i: { kind: string }) => i.kind === GASTO_ALTA;
  return {
    pending: itemsOwnedBy(items, owner).filter(isExpense),
    failed: useFailedOfflineItems().filter(isExpense),
  };
}

export type ExpenseOutcome =
  { status: "ok" } | { status: "queued" } | { status: "error"; error: unknown };

/** `send(body, dedupeKey)` guarda el gasto (o lo encola sin señal) y resuelve con lo que pasó. */
export function useExpenseSend() {
  const qc = useQueryClient();
  const h = useMemo(gastosHandlers, []);
  const { submit } = useOfflineSubmit({ handlers: h });
  return useCallback(
    (body: ExpenseBody, dedupeKey: string): Promise<ExpenseOutcome> =>
      new Promise((resolve) => {
        const owned = { ...body };
        const cb: SubmitCallbacks = {
          onSuccess: () => {
            void qc.invalidateQueries({ queryKey: gastosKeys.all });
            resolve({ status: "ok" });
          },
          onQueued: () => resolve({ status: "queued" }),
          onError: () => resolve({ status: "error", error: errors.get(owned) }),
          onConflict: () => resolve({ status: "error", error: errors.get(owned) }),
          dedupeKey,
        };
        void submit(GASTO_ALTA, owned, cb);
      }),
    [qc, submit],
  );
}
