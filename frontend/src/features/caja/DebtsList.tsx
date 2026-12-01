"use client";

import { useState } from "react";
import Link from "next/link";

import { SmartTable, type SmartColumn } from "@/components/data/SmartTable";
import { Badge } from "@/components/ui/badge";
import { JOB_STATUS } from "@/features/operacion/status";
import { formatStamp } from "@/features/operacion/time";
import { TOUCH_TARGET } from "@/features/operacion/touch";
import { formatARS } from "@/lib/money";
import { cn } from "@/lib/utils";
import { cajaErrorMessage } from "./errors";
import { useDebts } from "./queries";
import type { Debt } from "./types";

/** Una deuda en `FINALIZADO` está en el mostrador; en `COBRADO`/`RETIRADO` ya es mora (14.9). */
export function debtKind(status: Debt["status"]): "Mostrador" | "Mora" {
  return status === "FINALIZADO" ? "Mostrador" : "Mora";
}

/** Lista de deudas (`GET /cash/debts`): del más viejo al más nuevo. Se cobra desde el trabajo. */
export function DebtsList({ timeZone, canCharge }: { timeZone: string; canCharge: boolean }) {
  const [page, setPage] = useState({ limit: 25, offset: 0 });
  const debts = useDebts(page);

  const columns: SmartColumn<Debt>[] = [
    {
      key: "finished_at",
      header: "Terminó",
      cell: (d) => (d.finished_at ? formatStamp(d.finished_at, timeZone) : "—"),
      csvValue: (d) => (d.finished_at ? formatStamp(d.finished_at, timeZone) : ""),
    },
    { key: "customer_name", header: "Cliente" },
    { key: "vehicle_plate", header: "Patente" },
    {
      key: "status",
      header: "Situación",
      cell: (d) => (
        <span className="flex flex-wrap items-center gap-1">
          <Badge className={JOB_STATUS[d.status].tone}>{JOB_STATUS[d.status].label}</Badge>
          <span className="text-xs font-medium">{debtKind(d.status)}</span>
        </span>
      ),
      csvValue: (d) => `${JOB_STATUS[d.status].label} (${debtKind(d.status)})`,
    },
    {
      key: "total_cents",
      header: "Total",
      className: "text-right tabular-nums",
      cell: (d) => formatARS(d.total_cents),
      csvValue: (d) => formatARS(d.total_cents),
    },
    {
      key: "paid_cents",
      header: "Pagado",
      className: "text-right tabular-nums",
      cell: (d) => formatARS(d.paid_cents),
      csvValue: (d) => formatARS(d.paid_cents),
    },
    {
      key: "balance_cents",
      header: "Debe",
      className: "text-right font-semibold tabular-nums",
      cell: (d) => formatARS(d.balance_cents),
      csvValue: (d) => formatARS(d.balance_cents),
    },
  ];

  return (
    <section aria-labelledby="deudas-title" className="space-y-3">
      <h2 id="deudas-title" className="text-lg font-semibold">
        Deudas
      </h2>
      <SmartTable
        label="Trabajos con saldo pendiente"
        columns={columns}
        page={debts.data}
        getRowId={(d) => d.job_id}
        isLoading={debts.isLoading}
        error={debts.isError ? cajaErrorMessage(debts.error) : null}
        emptyMessage="Nadie debe nada."
        exportFilename="caja-deudas"
        onPageChange={(offset) => setPage((p) => ({ ...p, offset }))}
        onLimitChange={(limit) => setPage({ limit, offset: 0 })}
        renderActions={(d) => (
          <Link
            href={`/operacion/${d.job_id}`}
            className={cn(TOUCH_TARGET, "inline-flex items-center text-sm underline")}
          >
            {canCharge ? "Cobrar" : "Ver"}
          </Link>
        )}
      />
    </section>
  );
}
