"use client";

import { useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { Download } from "lucide-react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { cajaKeys } from "@/features/caja/queries";
import { Guard } from "@/features/operacion/Guard";
import { useBusinessTimeZone, usePaymentMethods } from "@/features/operacion/queries";
import { TOUCH_TARGET } from "@/features/operacion/touch";
import { useNow } from "@/features/operacion/useNow";
import { resumenKeys } from "@/features/resumen/queries";
import { ReasonDialog } from "@/features/turnos/ReasonDialog";
import { useIsOwner } from "@/hooks/usePermission";
import { downloadBlob } from "@/lib/download";
import { formatARS } from "@/lib/money";
import { addDays, isIsoDate, todayInZone } from "@/lib/period";
import { cn } from "@/lib/utils";
import { costosErrorMessage } from "./errors";
import { ExpenseForm, type MethodOption } from "./ExpenseForm";
import { gastosKeys, MAX_LIST_DAYS, useExpenses, useWithdrawals } from "./queries";
import { QueuedExpenses } from "./QueuedExpenses";
import { exportExpensesCsv, voidExpense, voidWithdrawal } from "./service";
import { useQueuedExpenses } from "./useGastosOffline";
import { WithdrawalForm } from "./WithdrawalForm";

const PAGE = 25;

function rangeProblem(from: string, to: string): string | null {
  if (!isIsoDate(from) || !isIsoDate(to)) return "Elegí las dos fechas.";
  if (to < from) return "El «hasta» no puede ser anterior al «desde».";
  if (addDays(from, MAX_LIST_DAYS - 1) < to) {
    return `El rango no puede pasar de ${MAX_LIST_DAYS} días.`;
  }
  return null;
}

/** "23/11" de un `YYYY-MM-DD` (el día calendario no tiene zona). */
const short = (iso: string) => `${iso.slice(8, 10)}/${iso.slice(5, 7)}`;

/**
 * `/gastos`: cargar y ver los gastos (permiso `GASTOS_REGISTRAR`) y, solo para el dueño, los retiros.
 * Corregir un gasto es anularlo y cargar otro (nada se borra).
 */
export function GastosPageClient() {
  return (
    <Guard permission="GASTOS_REGISTRAR" title="los gastos">
      <Gastos />
    </Guard>
  );
}

function Gastos() {
  const isOwner = useIsOwner();
  const timeZone = useBusinessTimeZone();
  const now = useNow(60_000);
  const today = todayInZone(new Date(now), timeZone);
  const methodsQ = usePaymentMethods();
  const methods: MethodOption[] = (methodsQ.data?.items ?? []).map((m) => ({
    id: m.id,
    label: m.label,
    forExpense: m.for_expense,
  }));
  const [tab, setTab] = useState<"gastos" | "retiros">("gastos");
  const [from, setFrom] = useState(() => `${today.slice(0, 8)}01`);
  const [to, setTo] = useState(today);
  const [offset, setOffset] = useState(0);
  const problem = rangeProblem(from, to);
  const filters = { from, to };
  const expenses = useExpenses(filters, { limit: PAGE, offset });
  const withdrawals = useWithdrawals(filters, { limit: PAGE, offset }, isOwner && problem === null);
  const waiting = useQueuedExpenses().pending.length;
  const qc = useQueryClient();
  const [voiding, setVoiding] = useState<{ kind: "gasto" | "retiro"; id: string } | null>(null);
  const [csvBusy, setCsvBusy] = useState(false);
  const [csvNote, setCsvNote] = useState<string | null>(null);

  async function csv() {
    setCsvBusy(true);
    setCsvNote(null);
    try {
      const { blob, truncated } = await exportExpensesCsv(filters);
      downloadBlob(blob, `gastos-${from}-${to}.csv`);
      setCsvNote(
        truncated ? "El archivo quedó incompleto: tiene solo las primeras 10.000 filas." : null,
      );
    } catch (e) {
      setCsvNote(costosErrorMessage(e));
    } finally {
      setCsvBusy(false);
    }
  }

  const active = tab === "gastos" ? expenses : withdrawals;
  const total = active.data?.total ?? 0;

  return (
    <section aria-labelledby="gastos-title" className="space-y-4">
      <div>
        <h1 id="gastos-title" className="text-2xl font-semibold">
          Gastos
        </h1>
        <p className="text-sm text-muted-foreground">
          Lo que sale del negocio. Cada gasto baja la caja del medio elegido y el resultado.
        </p>
      </div>

      {isOwner && (
        <div role="tablist" aria-label="Gastos o retiros" className="flex gap-2">
          {(["gastos", "retiros"] as const).map((t) => (
            <Button
              key={t}
              role="tab"
              aria-selected={tab === t}
              variant={tab === t ? "default" : "outline"}
              className={cn(TOUCH_TARGET)}
              onClick={() => {
                setTab(t);
                setOffset(0);
              }}
            >
              {t === "gastos" ? "Gastos" : "Retiros del dueño"}
            </Button>
          ))}
        </div>
      )}

      {tab === "gastos" ? (
        <>
          <ExpenseForm today={today} methods={methods} />
          <QueuedExpenses methods={methods} />
        </>
      ) : (
        <WithdrawalForm today={today} methods={methods} />
      )}

      <div className="flex flex-wrap items-end gap-3">
        <div className="space-y-1">
          <Label htmlFor="g-desde">Desde</Label>
          <Input
            id="g-desde"
            type="date"
            value={from}
            onChange={(e) => {
              setFrom(e.target.value);
              setOffset(0);
            }}
          />
        </div>
        <div className="space-y-1">
          <Label htmlFor="g-hasta">Hasta</Label>
          <Input
            id="g-hasta"
            type="date"
            value={to}
            onChange={(e) => {
              setTo(e.target.value);
              setOffset(0);
            }}
          />
        </div>
        {tab === "gastos" && (
          <Button
            variant="outline"
            className={cn(TOUCH_TARGET)}
            disabled={csvBusy || problem !== null}
            onClick={() => void csv()}
          >
            <Download aria-hidden="true" />
            Descargar CSV
          </Button>
        )}
      </div>
      {problem && (
        <p role="alert" className="text-sm text-destructive">
          {problem}
        </p>
      )}
      {csvNote && (
        <p role="status" className="text-sm text-muted-foreground">
          {csvNote}
        </p>
      )}

      {problem === null && active.isLoading && (
        <p className="text-sm text-muted-foreground">Cargando…</p>
      )}
      {problem === null && active.isError && (
        <p role="alert" className="text-sm text-destructive">
          {costosErrorMessage(active.error)}
        </p>
      )}
      {problem === null && tab === "gastos" && expenses.data && (
        <>
          {expenses.data.items.length === 0 ? (
            // Con algo sin enviar, «no hay gastos» se leería como que no se guardó.
            waiting === 0 && (
              <p className="text-sm text-muted-foreground">No hay gastos en este período.</p>
            )
          ) : (
            <ul className="divide-y rounded-lg border bg-card text-sm">
              {expenses.data.items.map((x) => (
                <li key={x.id} className="flex flex-wrap items-center justify-between gap-2 p-3">
                  <span className={cn(x.voided && "text-muted-foreground line-through")}>
                    {short(x.expense_date)} · <strong>{x.category}</strong>
                    {x.description ? ` · ${x.description}` : ""} · {x.payment_method_label}
                  </span>
                  <span className="flex items-center gap-3">
                    <span className="tabular-nums">{formatARS(x.amount_cents)}</span>
                    {x.voided ? (
                      <span className="text-xs text-muted-foreground">Anulado</span>
                    ) : (
                      <Button
                        size="sm"
                        variant="outline"
                        className={cn(TOUCH_TARGET)}
                        onClick={() => setVoiding({ kind: "gasto", id: x.id })}
                      >
                        Anular
                      </Button>
                    )}
                  </span>
                </li>
              ))}
            </ul>
          )}
        </>
      )}
      {problem === null && tab === "retiros" && withdrawals.data && (
        <>
          {withdrawals.data.items.length === 0 ? (
            <p className="text-sm text-muted-foreground">No hay retiros en este período.</p>
          ) : (
            <ul className="divide-y rounded-lg border bg-card text-sm">
              {withdrawals.data.items.map((w) => (
                <li key={w.id} className="flex flex-wrap items-center justify-between gap-2 p-3">
                  <span className={cn(w.voided && "text-muted-foreground line-through")}>
                    {short(w.withdrawal_date)} · <strong>{w.concept}</strong> ·{" "}
                    {w.payment_method_label}
                  </span>
                  <span className="flex items-center gap-3">
                    <span className="tabular-nums">{formatARS(w.amount_cents)}</span>
                    {w.voided ? (
                      <span className="text-xs text-muted-foreground">Anulado</span>
                    ) : (
                      <Button
                        size="sm"
                        variant="outline"
                        className={cn(TOUCH_TARGET)}
                        onClick={() => setVoiding({ kind: "retiro", id: w.id })}
                      >
                        Anular
                      </Button>
                    )}
                  </span>
                </li>
              ))}
            </ul>
          )}
        </>
      )}
      {problem === null && total > PAGE && (
        <div className="flex items-center justify-between text-sm">
          <Button
            variant="outline"
            className={cn(TOUCH_TARGET)}
            disabled={offset === 0}
            onClick={() => setOffset(Math.max(0, offset - PAGE))}
          >
            Anteriores
          </Button>
          <span>
            {offset + 1}–{Math.min(offset + PAGE, total)} de {total}
          </span>
          <Button
            variant="outline"
            className={cn(TOUCH_TARGET)}
            disabled={offset + PAGE >= total}
            onClick={() => setOffset(offset + PAGE)}
          >
            Siguientes
          </Button>
        </div>
      )}

      <ReasonDialog
        open={voiding !== null}
        onOpenChange={(open) => !open && setVoiding(null)}
        title={voiding?.kind === "retiro" ? "Anular retiro" : "Anular gasto"}
        description="Queda anulado, no se borra: deja de contar en la caja y el resultado. Para corregirlo, cargá uno nuevo. Escribí el motivo."
        label="Motivo"
        confirmLabel="Anular"
        variant="destructive"
        onSubmit={async (reason) => {
          if (!voiding) return;
          try {
            if (voiding.kind === "gasto") await voidExpense(voiding.id, reason);
            else await voidWithdrawal(voiding.id, reason);
          } catch (e) {
            throw new Error(costosErrorMessage(e));
          }
          await Promise.all([
            qc.invalidateQueries({ queryKey: gastosKeys.all }),
            qc.invalidateQueries({ queryKey: cajaKeys.all }),
            qc.invalidateQueries({ queryKey: resumenKeys.all }),
          ]);
        }}
      />
    </section>
  );
}
