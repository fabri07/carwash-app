"use client";

import { Button } from "@/components/ui/button";
import { GASTO_ALTA } from "@/features/gastos/useGastosOffline";
import { useOfflineQueueStatus } from "@/lib/useOfflineQueueStatus";
import { useOfflineQueueStore, type FailedItem } from "@/stores/offlineQueueStore";
import { useBusinessTimeZone } from "./queries";
import { formatStamp } from "./time";
import { KINDS } from "./useOperacionSubmit";

const ACTION_LABELS: Record<string, string> = {
  [KINDS.receive]: "la llegada",
  [KINDS.start]: "el inicio",
  [KINDS.finish]: "la finalización",
  [KINDS.pickUp]: "el retiro",
  [KINDS.cancelDelay]: "la cancelación por demora",
  [KINDS.pay]: "el cobro",
  [KINDS.tip]: "la propina",
  [KINDS.chargeDeliver]: "el cobro y la entrega",
  [KINDS.void]: "la anulación del cobro",
  [KINDS.inspection]: "la recepción",
  [KINDS.retrospective]: "la carga del trabajo",
  [KINDS.manualBooking]: "la carga del turno",
  [GASTO_ALTA]: "el gasto",
};

const actionLabel = (i: FailedItem) => ACTION_LABELS[i.kind] ?? "una acción";
/** Hora del toque en la zona del negocio, como el resto de las pantallas. */
const timeLabel = (i: FailedItem, timeZone: string) =>
  formatStamp(i.occurredAt ?? i.createdAt, timeZone);

/**
 * Pide un flush a la pantalla: el `useOperacionSubmit` que ya está montado (uno por pantalla,
 * con `autoSync`) escucha `online` y vacía la cola. No se monta otro hook solo para esto.
 */
const requestFlush = () => window.dispatchEvent(new Event("online"));

/**
 * Estado de la cola offline para la agenda y la pantalla del job: cuántos toques esperan señal, y
 * los que NO llegaron (conflictos por estado y rechazos definitivos). Un conflicto o un fallido
 * nunca se pierde en silencio: queda acá hasta que alguien lo descarta o lo reintenta. No muestra
 * datos del cliente, solo qué acción y a qué hora.
 */
export function QueueBanner() {
  const { pending, failed, conflicts, online } = useOfflineQueueStatus();
  const timeZone = useBusinessTimeZone();
  const store = useOfflineQueueStore.getState;
  if (pending === 0 && failed.length === 0 && conflicts.length === 0) return null;

  return (
    <div className="space-y-2" data-testid="queue-banner">
      {pending > 0 && (
        <p role="status" className="rounded-md border border-sky-300 p-3 text-sm">
          {online
            ? `Sincronizando ${pending} ${pending === 1 ? "toque guardado" : "toques guardados"}…`
            : `Sin conexión: ${pending} ${pending === 1 ? "toque guardado" : "toques guardados"} en el teléfono, se envían solos al volver la señal.`}
        </p>
      )}
      {conflicts.map((c) => (
        <div
          key={c.id}
          role="alert"
          className="flex flex-wrap items-center justify-between gap-2 rounded-md border border-amber-400 bg-amber-50 p-3 text-sm"
        >
          <span>
            No se aplicó {actionLabel(c)} de las {timeLabel(c, timeZone)}: el trabajo ya había
            cambiado de estado (otro dispositivo se adelantó). Revisá cómo quedó.
          </span>
          <Button variant="outline" onClick={() => store().dismissConflict(c.id)}>
            Entendido
          </Button>
        </div>
      ))}
      {failed.map((f) => (
        <div
          key={f.id}
          role="alert"
          className="flex flex-wrap items-center justify-between gap-2 rounded-md border border-destructive p-3 text-sm"
        >
          <span>
            No se pudo enviar {actionLabel(f)} de las {timeLabel(f, timeZone)}: el servidor la
            rechazó. Podés reintentarla o descartarla.
          </span>
          <span className="flex gap-2">
            <Button
              variant="outline"
              onClick={() => {
                store().retryFailed(f.id);
                requestFlush();
              }}
            >
              Reintentar
            </Button>
            <Button variant="outline" onClick={() => store().dismissFailed(f.id)}>
              Descartar
            </Button>
          </span>
        </div>
      ))}
    </div>
  );
}
