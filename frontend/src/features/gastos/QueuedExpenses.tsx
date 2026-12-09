"use client";

import { Button } from "@/components/ui/button";
import { TOUCH_TARGET } from "@/features/operacion/touch";
import { formatARS } from "@/lib/money";
import { cn } from "@/lib/utils";
import { useOfflineQueueStore, type QueuedItem } from "@/stores/offlineQueueStore";
import type { MethodOption } from "./ExpenseForm";
import type { ExpenseBody } from "./types";
import { useQueuedExpenses } from "./useGastosOffline";

/**
 * Los gastos cargados en este equipo que todavía no están en el servidor. Salen de la cola offline, no
 * de la lista: sin verlos, alguien los carga de nuevo y ahí sí se duplican. Un rechazado queda acá
 * hasta que se reintenta o se descarta. No dependen del filtro de fechas ni de tener señal.
 */
export function QueuedExpenses({ methods }: { methods: MethodOption[] }) {
  const { pending, failed } = useQueuedExpenses();
  const store = useOfflineQueueStore.getState;
  if (pending.length === 0 && failed.length === 0) return null;

  const describe = (item: QueuedItem) => {
    const x = item.payload as ExpenseBody;
    const method = methods.find((m) => m.id === x.payment_method_id)?.label;
    return (
      <span>
        {x.expense_date.slice(8, 10)}/{x.expense_date.slice(5, 7)} · <strong>{x.category}</strong>
        {x.description ? ` · ${x.description}` : ""}
        {method ? ` · ${method}` : ""} ·{" "}
        <span className="tabular-nums">{formatARS(x.amount_cents)}</span>
      </span>
    );
  };

  return (
    <ul
      aria-label="Gastos sin enviar"
      className="divide-y rounded-lg border border-sky-300 bg-card text-sm"
    >
      {pending.map((item) => (
        <li key={item.id} className="flex flex-wrap items-center justify-between gap-2 p-3">
          {describe(item)}
          <span className="font-medium text-sky-800">Pendiente de envío</span>
        </li>
      ))}
      {failed.map((item) => (
        <li key={item.id} className="flex flex-wrap items-center justify-between gap-2 p-3">
          {describe(item)}
          <span className="flex flex-wrap items-center gap-2">
            <span className="font-medium text-destructive">No se pudo enviar</span>
            <Button
              size="sm"
              variant="outline"
              className={cn(TOUCH_TARGET)}
              onClick={() => {
                store().retryFailed(item.id);
                // El envío montado en el layout escucha `online` y vacía la cola.
                window.dispatchEvent(new Event("online"));
              }}
            >
              Reintentar
            </Button>
            <Button
              size="sm"
              variant="outline"
              className={cn(TOUCH_TARGET)}
              onClick={() => store().dismissFailed(item.id)}
            >
              Descartar
            </Button>
          </span>
        </li>
      ))}
    </ul>
  );
}
