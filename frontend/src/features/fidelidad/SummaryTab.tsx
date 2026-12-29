"use client";

import { useState } from "react";
import Link from "next/link";

import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Pager } from "@/features/clientes/Pager";
import { formatDate } from "@/features/clientes/format";
import { useBusinessTimeZone } from "@/features/operacion/queries";
import { useCan } from "@/hooks/usePermission";
import { formatARS } from "@/lib/money";
import { addDays, isIsoDate } from "@/lib/period";
import type { CustomersPreset } from "./CustomersTab";
import { loyaltyError } from "./format";
import { PromoFilter } from "./PromoFilter";
import { PAGE_SIZE, useStampedJobs, useSummary } from "./queries";
import type { RewardsPreset } from "./RewardsTab";
import type { Range } from "./service";
import type { CustomerFilter, RewardFilter, Summary } from "./types";

function problem({ from, to }: Range): string | null {
  if (!isIsoDate(from) || !isIsoDate(to)) return "Elegí las dos fechas.";
  if (to < from) return "El «hasta» no puede ser anterior al «desde».";
  if (addDays(from, 365) < to) return "El rango no puede pasar de 366 días.";
  return null;
}

/** Un número del resumen; si la sesión puede ver su lista, tocarlo la abre (invariante F6). */
function Stat({ label, value, onOpen }: { label: string; value: string; onOpen?: () => void }) {
  const body = (
    <>
      <span className="block text-xs text-muted-foreground">{label}</span>
      <span className="mt-1 block text-lg font-semibold tabular-nums">{value}</span>
    </>
  );
  return onOpen ? (
    <button
      type="button"
      onClick={onOpen}
      className="min-h-touch rounded-xl border bg-card p-3 text-left hover:bg-accent"
    >
      {body}
    </button>
  ) : (
    <div className="rounded-xl border bg-card p-3">{body}</div>
  );
}

function StampedList({ range, promoId }: { range: Range; promoId: string }) {
  const [offset, setOffset] = useState(0);
  const timeZone = useBusinessTimeZone();
  const query = useStampedJobs({
    ...range,
    limit: PAGE_SIZE,
    offset,
    ...(promoId ? { promo_id: promoId } : {}),
  });
  const data = query.data;
  if (query.isError) {
    return (
      <p role="alert" className="text-sm text-destructive">
        {loyaltyError(query.error)}
      </p>
    );
  }
  if (!data) return <p className="text-sm text-muted-foreground">Cargando…</p>;
  return (
    <section aria-labelledby="stamped-title" className="space-y-2">
      <h2 id="stamped-title" className="text-lg font-semibold">
        Trabajos que sumaron: {formatARS(data.total_cents)}
      </h2>
      <ul className="divide-y rounded-lg border bg-card text-sm">
        {data.items.map((j) => (
          <li key={j.job_id} className="flex justify-between gap-3 p-3">
            <Link href={`/operacion/${j.job_id}`} className="underline">
              {j.customer_name ?? "Sin nombre"} · {formatDate(j.arrived_at, timeZone)}
            </Link>
            <span className="tabular-nums">{formatARS(j.amount_cents)}</span>
          </li>
        ))}
      </ul>
      <Pager
        total={data.total}
        limit={PAGE_SIZE}
        offset={offset}
        shown={data.items.length}
        onOffset={setOffset}
      />
    </section>
  );
}

export function SummaryTab({
  range,
  onRange,
  onCustomers,
  onRewards,
}: {
  range: Range;
  onRange: (range: Range) => void;
  onCustomers: (preset: CustomersPreset) => void;
  onRewards: (preset: RewardsPreset) => void;
}) {
  const can = useCan();
  const named = can("CLIENTES_VER");
  const [promoId, setPromoId] = useState("");
  const [stamped, setStamped] = useState(false);
  const bad = problem(range);
  const summary = useSummary({ ...range, ...(promoId ? { promo_id: promoId } : {}) }, bad === null);
  const s: Summary | undefined = summary.data;

  const customers = (filter: CustomerFilter) =>
    named ? () => onCustomers({ filter, promoId, range }) : undefined;
  const rewards = (status: RewardFilter, inRange: boolean) =>
    named ? () => onRewards({ status, promoId, range: inRange ? range : null }) : undefined;

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-end gap-3">
        <div className="space-y-1">
          <Label htmlFor="f-desde">Desde</Label>
          <Input
            id="f-desde"
            type="date"
            value={range.from}
            onChange={(e) => onRange({ ...range, from: e.target.value })}
          />
        </div>
        <div className="space-y-1">
          <Label htmlFor="f-hasta">Hasta</Label>
          <Input
            id="f-hasta"
            type="date"
            value={range.to}
            onChange={(e) => onRange({ ...range, to: e.target.value })}
          />
        </div>
        <PromoFilter value={promoId} onChange={setPromoId} />
      </div>
      {bad && (
        <p role="alert" className="text-sm text-destructive">
          {bad}
        </p>
      )}
      {summary.isError && (
        <p role="alert" className="text-sm text-destructive">
          {loyaltyError(summary.error)}
        </p>
      )}
      {summary.isLoading && bad === null && (
        <p className="text-sm text-muted-foreground">Cargando…</p>
      )}
      {s && bad === null && (
        <>
          <h2 className="text-lg font-semibold">Hoy</h2>
          <div className="grid gap-2 sm:grid-cols-3">
            <Stat
              label="Clientes con tarjeta"
              value={String(s.customers_with_card)}
              onOpen={customers("CON_TARJETA")}
            />
            <Stat
              label="A un paso del premio"
              value={String(s.one_away)}
              onOpen={customers("A_UNO")}
            />
            <Stat
              label="Premios disponibles"
              value={String(s.rewards_available)}
              onOpen={rewards("DISPONIBLE", false)}
            />
          </div>
          <h2 className="text-lg font-semibold">En el período</h2>
          <div className="grid gap-2 sm:grid-cols-3">
            <Stat
              label="Premios canjeados"
              value={String(s.rewards_redeemed)}
              onOpen={rewards("CANJEADO", true)}
            />
            <Stat
              label="Premios vencidos"
              value={String(s.rewards_expired)}
              onOpen={rewards("VENCIDO", true)}
            />
            <Stat
              label="Costo de los premios"
              value={formatARS(s.reward_cost_cents)}
              onOpen={rewards("CANJEADO", true)}
            />
            <Stat
              label="Plata de trabajos que sumaron"
              value={formatARS(s.stamped_revenue_cents)}
              onOpen={named ? () => setStamped(true) : undefined}
            />
            <Stat
              label="Clientes que vinieron"
              value={String(s.visitors)}
              onOpen={customers("VISITARON")}
            />
            <Stat label="Volvieron" value={String(s.returning)} onOpen={customers("VUELVEN")} />
          </div>
          {!named && (
            <p className="text-xs text-muted-foreground">
              Para ver las listas hace falta el permiso de clientes.
            </p>
          )}
          {stamped && (
            // Otras fechas u otra promo son otra lista: arranca en la primera página.
            <StampedList
              key={`${range.from}|${range.to}|${promoId}`}
              range={range}
              promoId={promoId}
            />
          )}
        </>
      )}
    </div>
  );
}
