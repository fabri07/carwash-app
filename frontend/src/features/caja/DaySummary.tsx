"use client";

import { useState } from "react";
import { useQueryClient } from "@tanstack/react-query";

import { Button } from "@/components/ui/button";
import { TOUCH_TARGET } from "@/features/operacion/touch";
import { ReasonDialog } from "@/features/turnos/ReasonDialog";
import { formatARS } from "@/lib/money";
import { cn } from "@/lib/utils";
import { ClosingDialog } from "./ClosingDialog";
import { cajaErrorMessage } from "./errors";
import { cajaKeys } from "./queries";
import { voidClosing } from "./service";
import type { CashDay, Closing, MethodCash } from "./types";

function Stat({ label, value, hint }: { label: string; value: string; hint?: string }) {
  return (
    <div className="rounded-lg border bg-card p-3">
      <dt className="text-xs font-medium text-muted-foreground">{label}</dt>
      <dd className="text-xl font-semibold tabular-nums">{value}</dd>
      {hint && <p className="text-xs text-muted-foreground">{hint}</p>}
    </div>
  );
}

/** "Sobrante", "Faltante" o "Cuadra": se muestra, nunca se corrige solo (M11). */
function differenceText(cents: number): string {
  if (cents === 0) return "Cuadra";
  return `${cents > 0 ? "Sobrante" : "Faltante"} ${formatARS(Math.abs(cents))}`;
}

function ClosingInfo({ closing }: { closing: Closing }) {
  return (
    <dl className="grid grid-cols-2 gap-x-3 gap-y-1 text-sm sm:grid-cols-4">
      <div>
        <dt className="text-xs text-muted-foreground">Había al abrir</dt>
        <dd className="tabular-nums">{formatARS(closing.opening_cents)}</dd>
      </div>
      <div>
        <dt className="text-xs text-muted-foreground">Esperado al cerrar</dt>
        <dd className="tabular-nums">{formatARS(closing.expected_cents)}</dd>
      </div>
      <div>
        <dt className="text-xs text-muted-foreground">Contado</dt>
        <dd className="tabular-nums">{formatARS(closing.counted_cents)}</dd>
      </div>
      <div>
        <dt className="text-xs text-muted-foreground">Diferencia</dt>
        <dd
          className={cn(
            "font-semibold tabular-nums",
            closing.difference_cents !== 0 && "text-destructive",
          )}
        >
          {differenceText(closing.difference_cents)}
        </dd>
      </div>
      {closing.notes && (
        <p className="col-span-full text-xs text-muted-foreground">{closing.notes}</p>
      )}
    </dl>
  );
}

function MethodCard({
  method,
  warnUnclosed,
  canClose,
  onClose,
  onVoid,
}: {
  method: MethodCash;
  warnUnclosed: boolean;
  canClose: boolean;
  onClose: () => void;
  onVoid: (closing: Closing) => void;
}) {
  const closing = method.closing && !method.closing.voided ? method.closing : null;
  return (
    <li className="space-y-3 rounded-lg border bg-card p-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h3 className="text-base font-semibold">{method.label}</h3>
        {closing ? (
          <span className="text-xs font-medium text-green-700">Caja cerrada</span>
        ) : (
          warnUnclosed && <span className="text-xs font-medium text-amber-800">Sin cerrar</span>
        )}
      </div>
      <dl className="grid grid-cols-2 gap-x-3 gap-y-1 text-sm sm:grid-cols-5">
        <div>
          <dt className="text-xs text-muted-foreground">Entradas</dt>
          <dd className="tabular-nums">{formatARS(method.entries_cents)}</dd>
        </div>
        <div>
          <dt className="text-xs text-muted-foreground">Salidas</dt>
          <dd className="tabular-nums">{formatARS(method.exits_cents)}</dd>
        </div>
        <div>
          <dt className="text-xs text-muted-foreground">Caja (neto)</dt>
          <dd className="font-semibold tabular-nums">{formatARS(method.net_cents)}</dd>
        </div>
        <div>
          <dt className="text-xs text-muted-foreground">Comisión</dt>
          <dd className="tabular-nums">{formatARS(method.commission_cents)}</dd>
        </div>
        <div>
          <dt className="text-xs text-muted-foreground">Neto menos comisión</dt>
          <dd className="tabular-nums">{formatARS(method.net_after_commission_cents)}</dd>
        </div>
      </dl>
      {method.refunds_cents > 0 && (
        <p className="text-xs text-muted-foreground">
          Devoluciones a clientes (dentro de las salidas): {formatARS(method.refunds_cents)}
        </p>
      )}
      {closing && <ClosingInfo closing={closing} />}
      {canClose && (
        <div>
          {closing ? (
            <Button
              variant="outline"
              size="sm"
              className={TOUCH_TARGET}
              onClick={() => onVoid(closing)}
            >
              Anular cierre
            </Button>
          ) : (
            <Button variant="outline" className={TOUCH_TARGET} onClick={onClose}>
              Cerrar caja de {method.label}
            </Button>
          )}
        </div>
      )}
    </li>
  );
}

/**
 * Resumen del día (FASE-7-CONTRATO §5.1): facturado, cobrado, propinas, comisiones, el "debe" separado en
 * mostrador y mora, y la caja por medio con su cierre opcional. Los importes salen tal cual del
 * servidor, en centavos enteros: acá no se recalcula nada.
 */
export function DaySummary({
  day,
  date,
  canClose,
}: {
  day: CashDay;
  date: string;
  canClose: boolean;
}) {
  const qc = useQueryClient();
  const [closing, setClosing] = useState<MethodCash | null>(null);
  const [voiding, setVoiding] = useState<Closing | null>(null);
  // Un día sin cerrar avisa solo si el negocio ya usa los cierres.
  const warnUnclosed = day.uses_closings;

  return (
    <section aria-labelledby="resumen-title" className="space-y-4">
      <h2 id="resumen-title" className="text-lg font-semibold">
        Resumen del día
      </h2>
      <dl className="grid grid-cols-2 gap-3 lg:grid-cols-3">
        <Stat
          label="Facturado"
          value={formatARS(day.invoiced_cents)}
          hint={`${day.invoiced_jobs} ${day.invoiced_jobs === 1 ? "trabajo terminado" : "trabajos terminados"}`}
        />
        <Stat label="Cobrado" value={formatARS(day.collected_cents)} hint="Sin propinas" />
        <Stat label="Propinas" value={formatARS(day.tips_cents)} />
        <Stat label="Caja del día" value={formatARS(day.cash_cents)} hint="Incluye propinas" />
        <Stat label="Comisiones" value={formatARS(day.commissions_cents)} />
        <Stat
          label="Caja neta de comisiones"
          value={formatARS(day.net_cents)}
          hint="Caja del día menos comisiones"
        />
      </dl>
      {day.refund_commission_cents !== 0 && (
        <p className="text-xs text-muted-foreground">
          Comisión de devoluciones (informativa, no entra al neto):{" "}
          {formatARS(day.refund_commission_cents)}
        </p>
      )}

      <div className="space-y-2">
        <h3 className="text-base font-semibold">Lo que se debe</h3>
        <dl className="grid gap-3 sm:grid-cols-2">
          <Stat
            label="En el mostrador"
            value={formatARS(day.pending_cents)}
            hint={`${day.debtors} ${day.debtors === 1 ? "cliente" : "clientes"} todavía en el local`}
          />
          <Stat
            label="Mora"
            value={formatARS(day.arrears_cents)}
            hint={`${day.arrears_debtors} ${day.arrears_debtors === 1 ? "cliente" : "clientes"} que ya se fueron debiendo`}
          />
        </dl>
      </div>

      <div className="space-y-2">
        <h3 className="text-base font-semibold">Caja por medio</h3>
        {day.methods.length === 0 ? (
          <p className="text-sm text-muted-foreground">No hay movimientos este día.</p>
        ) : (
          <ul className="space-y-3">
            {day.methods.map((m) => (
              <MethodCard
                key={m.payment_method_id}
                method={m}
                warnUnclosed={warnUnclosed}
                canClose={canClose}
                onClose={() => setClosing(m)}
                onVoid={setVoiding}
              />
            ))}
          </ul>
        )}
      </div>

      {closing && <ClosingDialog method={closing} date={date} onClose={() => setClosing(null)} />}
      <ReasonDialog
        open={voiding !== null}
        onOpenChange={(open) => !open && setVoiding(null)}
        title="Anular cierre"
        description="El cierre queda anulado y se puede cargar otro para el mismo día y medio. Escribí el motivo."
        label="Motivo"
        confirmLabel="Anular cierre"
        variant="destructive"
        onSubmit={async (reason) => {
          if (!voiding) return;
          try {
            await voidClosing(voiding.id, reason);
          } catch (e) {
            throw new Error(cajaErrorMessage(e));
          }
          await qc.invalidateQueries({ queryKey: cajaKeys.all });
        }}
      />
    </section>
  );
}
