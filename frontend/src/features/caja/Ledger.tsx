"use client";

import { useState } from "react";
import Link from "next/link";
import { Download } from "lucide-react";

import { SmartTable, type SmartColumn } from "@/components/data/SmartTable";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { NativeSelect } from "@/components/ui/native-select";
import { TOUCH_TARGET } from "@/features/operacion/touch";
import { formatStamp } from "@/features/operacion/time";
import { apiErrorCode } from "@/lib/errors";
import { formatARS } from "@/lib/money";
import { addDays, isIsoDate } from "@/lib/period";
import { cn } from "@/lib/utils";
import { MAX_RANGE_DAYS, useMovements } from "./queries";
import { cajaErrorMessage } from "./errors";
import { exportMovementsCsv } from "./service";
import type { Movement, MovementFilters, MovementKind } from "./types";

export interface LedgerState {
  from: string;
  to: string;
  method: string;
  kind: string;
  offset: number;
  limit: number;
}

const KIND_LABELS: Record<MovementKind, string> = {
  COBRO: "Cobro",
  DEVOLUCION: "Devolución",
  AJUSTE: "Ajuste",
  PROPINA: "Propina",
  GASTO: "Gasto",
  RETIRO: "Retiro del dueño",
  PAGO_EMPLEADO: "Pago al personal",
};
const KINDS = Object.keys(KIND_LABELS) as MovementKind[];

/** Días entre dos fechas ISO (inclusive), en UTC: la fecha calendario no tiene horario de verano. */
function daysSpan(from: string, to: string): number {
  return (
    Math.round((Date.parse(`${to}T00:00:00Z`) - Date.parse(`${from}T00:00:00Z`)) / 86_400_000) + 1
  );
}

/** Valida el rango del libro: fechas válidas, orden y tope de 93 días. `null` = sirve. */
export function rangeError(from: string, to: string): string | null {
  if (!isIsoDate(from) || !isIsoDate(to)) return "Elegí las dos fechas del libro.";
  if (from > to) return "La fecha “desde” no puede ser posterior a “hasta”.";
  if (daysSpan(from, to) > MAX_RANGE_DAYS) {
    return `El libro admite hasta ${MAX_RANGE_DAYS} días por vez. Acortá el rango.`;
  }
  return null;
}

/**
 * Libro de movimientos: tabla paginada por el servidor con los filtros en la URL (los maneja
 * `CajaPageClient`; este componente solo los muestra y avisa). El CSV baja TODO lo filtrado, no la
 * página; si el servidor lo recortó (tope de 10.000 filas) se avisa.
 */
export function Ledger({
  state,
  timeZone,
  methods,
  onChange,
}: {
  state: LedgerState;
  timeZone: string;
  methods: { id: string; label: string }[];
  onChange: (patch: Partial<LedgerState>) => void;
}) {
  const error = rangeError(state.from, state.to);
  const kind = KINDS.find((k) => k === state.kind);
  const filters: MovementFilters = {
    from: state.from,
    to: state.to,
    ...(state.method ? { payment_method_id: state.method } : {}),
    ...(kind ? { kind } : {}),
  };
  const query = useMovements(filters, { limit: state.limit, offset: state.offset }, error === null);
  const [csvBusy, setCsvBusy] = useState(false);
  const [csvNotice, setCsvNotice] = useState<{
    tone: "error" | "warn" | "ok";
    text: string;
  } | null>(null);

  async function downloadCsv() {
    setCsvBusy(true);
    setCsvNotice(null);
    try {
      const { blob, truncated } = await exportMovementsCsv(filters);
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = `caja-movimientos-${state.from}-${state.to}.csv`;
      document.body.appendChild(a);
      a.click();
      a.remove();
      // Safari/iOS arranca la descarga de forma asíncrona: no se libera el blob al instante.
      setTimeout(() => URL.revokeObjectURL(url), 1500);
      setCsvNotice(
        truncated
          ? {
              tone: "warn",
              text: "El archivo quedó incompleto: tiene solo las primeras 10.000 filas. Acortá el rango o filtrá por medio para bajar el resto.",
            }
          : { tone: "ok", text: "Archivo descargado con todos los movimientos del filtro." },
      );
    } catch (e) {
      setCsvNotice({
        tone: "error",
        text:
          apiErrorCode(e) === "VALIDATION_ERROR"
            ? cajaErrorMessage(e)
            : "No se pudo descargar el CSV. Probá de nuevo.",
      });
    } finally {
      setCsvBusy(false);
    }
  }

  const columns: SmartColumn<Movement>[] = [
    {
      key: "occurred_at",
      header: "Fecha",
      cell: (m) => formatStamp(m.occurred_at, timeZone),
      csvValue: (m) => formatStamp(m.occurred_at, timeZone),
    },
    { key: "payment_method_label", header: "Medio" },
    {
      key: "kind",
      header: "Tipo",
      cell: (m) => `${KIND_LABELS[m.kind]}${m.payment_kind === "SEÑA" ? " (seña)" : ""}`,
      csvValue: (m) => KIND_LABELS[m.kind],
    },
    {
      key: "amount_cents",
      header: "Importe",
      className: "text-right tabular-nums",
      cell: (m) => formatARS(m.direction === "SALIDA" ? -m.amount_cents : m.amount_cents),
      csvValue: (m) => formatARS(m.direction === "SALIDA" ? -m.amount_cents : m.amount_cents),
    },
    {
      key: "commission_cents",
      header: "Comisión",
      className: "text-right tabular-nums",
      cell: (m) => (m.commission_cents === null ? "—" : formatARS(m.commission_cents)),
      csvValue: (m) => (m.commission_cents === null ? "" : formatARS(m.commission_cents)),
    },
    {
      key: "job",
      header: "Trabajo",
      cell: (m) =>
        m.job_id ? (
          <Link
            href={`/operacion/${m.job_id}`}
            className={cn(TOUCH_TARGET, "inline-flex items-center underline")}
          >
            Ver trabajo
          </Link>
        ) : (
          "—"
        ),
      exportable: false,
    },
  ];

  const fieldId = (s: string) => `ledger-${s}`;

  return (
    <section aria-labelledby="libro-title" className="space-y-3">
      <h2 id="libro-title" className="text-lg font-semibold">
        Libro de movimientos
      </h2>
      <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
        <div className="space-y-1">
          <Label htmlFor={fieldId("from")}>Desde</Label>
          <Input
            id={fieldId("from")}
            type="date"
            className={TOUCH_TARGET}
            value={state.from}
            onChange={(e) => onChange({ from: e.target.value, offset: 0 })}
          />
        </div>
        <div className="space-y-1">
          <Label htmlFor={fieldId("to")}>Hasta</Label>
          <Input
            id={fieldId("to")}
            type="date"
            className={TOUCH_TARGET}
            value={state.to}
            onChange={(e) => onChange({ to: e.target.value, offset: 0 })}
          />
        </div>
        <div className="space-y-1">
          <Label htmlFor={fieldId("method")}>Medio</Label>
          <NativeSelect
            id={fieldId("method")}
            value={state.method}
            onChange={(e) => onChange({ method: e.target.value, offset: 0 })}
          >
            <option value="">Todos</option>
            {methods.map((m) => (
              <option key={m.id} value={m.id}>
                {m.label}
              </option>
            ))}
          </NativeSelect>
        </div>
        <div className="space-y-1">
          <Label htmlFor={fieldId("kind")}>Tipo</Label>
          <NativeSelect
            id={fieldId("kind")}
            value={state.kind}
            onChange={(e) => onChange({ kind: e.target.value, offset: 0 })}
          >
            <option value="">Todos</option>
            {KINDS.map((k) => (
              <option key={k} value={k}>
                {KIND_LABELS[k]}
              </option>
            ))}
          </NativeSelect>
        </div>
      </div>
      <div className="flex flex-wrap gap-2">
        <Button
          variant="outline"
          size="sm"
          className={TOUCH_TARGET}
          onClick={() => onChange({ from: addDays(state.to, -6), offset: 0 })}
          disabled={!isIsoDate(state.to)}
        >
          Últimos 7 días
        </Button>
      </div>
      {error && (
        <p role="alert" className="text-sm text-destructive">
          {error}
        </p>
      )}
      {csvNotice && (
        <p
          role={csvNotice.tone === "error" ? "alert" : "status"}
          className={cn(
            "rounded-md border p-3 text-sm",
            csvNotice.tone === "error" && "border-destructive text-destructive",
            csvNotice.tone === "warn" && "border-amber-300 bg-amber-50",
          )}
        >
          {csvNotice.text}
        </p>
      )}
      {error === null && (
        <SmartTable
          label="Movimientos de caja"
          columns={columns}
          page={query.data}
          getRowId={(m) => m.id}
          isLoading={query.isLoading}
          error={query.isError ? cajaErrorMessage(query.error) : null}
          emptyMessage="No hay movimientos con estos filtros."
          exportFilename="caja-pagina"
          onPageChange={(offset) => onChange({ offset })}
          onLimitChange={(limit) => onChange({ limit, offset: 0 })}
          toolbarActions={
            <Button
              variant="outline"
              size="sm"
              className={TOUCH_TARGET}
              disabled={csvBusy}
              onClick={() => void downloadCsv()}
            >
              <Download aria-hidden="true" />
              Descargar CSV (todo el filtro)
            </Button>
          }
        />
      )}
    </section>
  );
}
