"use client";

import { useState } from "react";
import { Download } from "lucide-react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { costosErrorMessage } from "@/features/gastos/errors";
import { Guard } from "@/features/operacion/Guard";
import { useBusinessTimeZone } from "@/features/operacion/queries";
import { TOUCH_TARGET } from "@/features/operacion/touch";
import { useNow } from "@/features/operacion/useNow";
import { downloadBlob } from "@/lib/download";
import { formatARS } from "@/lib/money";
import { addDays, isIsoDate, todayInZone } from "@/lib/period";
import { cn } from "@/lib/utils";
import { MAX_RESULT_DAYS, useResult } from "./queries";
import { exportResultCsv } from "./service";

function problem(from: string, to: string): string | null {
  if (!isIsoDate(from) || !isIsoDate(to)) return "Elegí las dos fechas.";
  if (to < from) return "El «hasta» no puede ser anterior al «desde».";
  if (addDays(from, MAX_RESULT_DAYS - 1) < to) {
    return `El rango no puede pasar de ${MAX_RESULT_DAYS} días.`;
  }
  return null;
}

function Line({
  label,
  cents,
  sign,
  strong,
}: {
  label: string;
  cents: number;
  sign?: "+" | "−";
  strong?: boolean;
}) {
  return (
    <div className={cn("flex justify-between gap-3 py-2", strong && "font-semibold")}>
      <dt>
        {sign && <span aria-hidden="true">{sign} </span>}
        {label}
      </dt>
      <dd className="tabular-nums">{formatARS(cents)}</dd>
    </div>
  );
}

/**
 * `/resumen`: resultado operativo y dinero disponible de un período (base caja). Los ingresos son los
 * mismos que los del resumen del día; los retiros no tocan el resultado (R1): solo bajan lo disponible.
 */
export function ResumenPageClient() {
  return (
    <Guard permission="REPORTES_VER" title="la pantalla de Resumen">
      <Resumen />
    </Guard>
  );
}

function Resumen() {
  const timeZone = useBusinessTimeZone();
  const today = todayInZone(new Date(useNow(60_000)), timeZone);
  const [from, setFrom] = useState(() => `${today.slice(0, 8)}01`);
  const [to, setTo] = useState(today);
  const bad = problem(from, to);
  const result = useResult(from, to, bad === null);
  const [csvBusy, setCsvBusy] = useState(false);
  const [csvError, setCsvError] = useState<string | null>(null);

  async function csv() {
    setCsvBusy(true);
    setCsvError(null);
    try {
      downloadBlob(await exportResultCsv(from, to), `resultado-${from}-${to}.csv`);
    } catch (e) {
      setCsvError(costosErrorMessage(e));
    } finally {
      setCsvBusy(false);
    }
  }

  const r = result.data;
  return (
    <section aria-labelledby="resumen-title" className="space-y-4">
      <div>
        <h1 id="resumen-title" className="text-2xl font-semibold">
          Resumen
        </h1>
        <p className="text-sm text-muted-foreground">
          Lo que entró y lo que salió en el período (según la caja, no según lo facturado).
        </p>
      </div>
      <div className="flex flex-wrap items-end gap-3">
        <div className="space-y-1">
          <Label htmlFor="r-desde">Desde</Label>
          <Input id="r-desde" type="date" value={from} onChange={(e) => setFrom(e.target.value)} />
        </div>
        <div className="space-y-1">
          <Label htmlFor="r-hasta">Hasta</Label>
          <Input id="r-hasta" type="date" value={to} onChange={(e) => setTo(e.target.value)} />
        </div>
        <Button
          variant="outline"
          className={cn(TOUCH_TARGET)}
          disabled={csvBusy || bad !== null}
          onClick={() => void csv()}
        >
          <Download aria-hidden="true" />
          Descargar CSV
        </Button>
      </div>
      {bad && (
        <p role="alert" className="text-sm text-destructive">
          {bad}
        </p>
      )}
      {csvError && (
        <p role="alert" className="text-sm text-destructive">
          {csvError}
        </p>
      )}
      {result.isLoading && bad === null && (
        <p className="text-sm text-muted-foreground">Cargando…</p>
      )}
      {result.isError && (
        <p role="alert" className="text-sm text-destructive">
          {costosErrorMessage(result.error)}
        </p>
      )}
      {r && bad === null && (
        <>
          <dl className="divide-y rounded-xl border bg-card px-4 text-sm">
            <Line label="Cobrado" cents={r.collected_cents} />
            <Line label="Propinas" cents={r.tips_cents} sign="+" />
            <Line label="Ingresos" cents={r.income_cents} strong />
            <Line label="Comisiones de los medios" cents={r.commissions_cents} sign="−" />
            <Line label="Gastos" cents={r.expenses_cents} sign="−" />
            <Line label="Pagos al personal" cents={r.staff_paid_cents} sign="−" />
            <Line label="Resultado operativo" cents={r.operating_result_cents} strong />
            {/* Solo el dueño ve los retiros y lo disponible: para el resto el servidor manda null. */}
            {r.withdrawals_cents !== null && (
              <Line label="Retiros del dueño" cents={r.withdrawals_cents} sign="−" />
            )}
            {r.available_cents !== null && (
              <Line label="Dinero disponible" cents={r.available_cents} strong />
            )}
          </dl>
          <p className="text-xs text-muted-foreground">
            Informativo, no entra a la cuenta: facturado {formatARS(r.invoiced_cents)} · pagos al
            personal pendientes {formatARS(r.staff_pending_cents)}.
          </p>
          {r.expenses_by_category.length > 0 && (
            <div className="space-y-2">
              <h2 className="text-lg font-semibold">Gastos por categoría</h2>
              <ul className="divide-y rounded-lg border bg-card text-sm">
                {r.expenses_by_category.map((c) => (
                  <li key={c.category} className="flex justify-between gap-3 p-3">
                    <span>{c.category}</span>
                    <span className="tabular-nums">{formatARS(c.amount_cents)}</span>
                  </li>
                ))}
              </ul>
            </div>
          )}
        </>
      )}
    </section>
  );
}
