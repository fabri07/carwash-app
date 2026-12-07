"use client";

import { formatStamp } from "@/features/operacion/time";
import { formatARS } from "@/lib/money";
import { cajaErrorMessage } from "./errors";
import { useTips } from "./queries";

/**
 * Bolsa de propinas del período (D7-7): solo se muestra, el dueño la reparte a mano. La patente llega
 * enmascarada del servidor (últimos 3). Por medio: lo bruto, la comisión de ese medio y el neto.
 */
export function TipsBagPanel({
  from,
  to,
  timeZone,
  enabled,
}: {
  from: string;
  to: string;
  timeZone: string;
  enabled: boolean;
}) {
  const tips = useTips(from, to, enabled);
  return (
    <section aria-labelledby="bolsa-title" className="space-y-3">
      <h2 id="bolsa-title" className="text-lg font-semibold">
        Bolsa de propinas
      </h2>
      {tips.isLoading && <p className="text-sm text-muted-foreground">Cargando…</p>}
      {tips.isError && (
        <p role="alert" className="text-sm text-destructive">
          {cajaErrorMessage(tips.error)}
        </p>
      )}
      {tips.data && (
        <>
          <dl className="grid grid-cols-3 gap-3">
            <div className="rounded-lg border bg-card p-3">
              <dt className="text-xs font-medium text-muted-foreground">Total</dt>
              <dd className="text-xl font-semibold tabular-nums">
                {formatARS(tips.data.gross_cents)}
              </dd>
            </div>
            <div className="rounded-lg border bg-card p-3">
              <dt className="text-xs font-medium text-muted-foreground">Comisión</dt>
              <dd className="text-xl font-semibold tabular-nums">
                {formatARS(tips.data.commission_cents)}
              </dd>
            </div>
            <div className="rounded-lg border bg-card p-3">
              <dt className="text-xs font-medium text-muted-foreground">Neto a repartir</dt>
              <dd className="text-xl font-semibold tabular-nums">
                {formatARS(tips.data.net_cents)}
              </dd>
            </div>
          </dl>
          <p className="text-sm text-muted-foreground">
            Repartido (o cargado como pendiente): {formatARS(tips.data.distributed_cents)} · Sin
            repartir: {formatARS(tips.data.undistributed_cents)}
          </p>
          {tips.data.truncated && (
            <p role="status" className="rounded-md border border-amber-300 bg-amber-50 p-3 text-sm">
              Hay más propinas de las que entran en el detalle: los totales son completos, la lista
              muestra solo las primeras.
            </p>
          )}
          {tips.data.by_method.length > 0 && (
            <ul className="space-y-1 text-sm">
              {tips.data.by_method.map((m) => (
                <li key={m.payment_method_id} className="flex flex-wrap justify-between gap-2">
                  <span className="font-medium">{m.label}</span>
                  <span className="tabular-nums">
                    {formatARS(m.gross_cents)} − comisión {formatARS(m.commission_cents)} ={" "}
                    {formatARS(m.net_cents)}
                  </span>
                </li>
              ))}
            </ul>
          )}
          {tips.data.lines.length === 0 ? (
            <p className="text-sm text-muted-foreground">No hay propinas en este período.</p>
          ) : (
            <ul className="divide-y rounded-lg border bg-card text-sm">
              {tips.data.lines.map((l) => (
                <li key={l.payment_id} className="flex flex-wrap justify-between gap-2 p-3">
                  <span>
                    {formatStamp(l.occurred_at, timeZone)} · {l.payment_method_label}
                    {l.plate_masked ? ` · ${l.plate_masked}` : ""}
                  </span>
                  <span className="tabular-nums">{formatARS(l.amount_cents)}</span>
                </li>
              ))}
            </ul>
          )}
        </>
      )}
    </section>
  );
}
