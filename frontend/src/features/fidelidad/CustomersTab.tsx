"use client";

import { useState } from "react";
import Link from "next/link";

import { Label } from "@/components/ui/label";
import { Input } from "@/components/ui/input";
import { NativeSelect } from "@/components/ui/native-select";
import { Pager } from "@/features/clientes/Pager";
import { formatDay, loyaltyError, progressLabel } from "./format";
import { useCan } from "@/hooks/usePermission";
import { PromoFilter } from "./PromoFilter";
import { PAGE_SIZE, useLoyaltyCustomers } from "./queries";
import type { Range } from "./service";
import type { CustomerFilter } from "./types";

export const CUSTOMER_FILTERS: Record<CustomerFilter, string> = {
  TODOS: "Todos",
  CON_TARJETA: "Con tarjeta",
  A_UNO: "A un paso del premio",
  VISITARON: "Vinieron en el período",
  VUELVEN: "Volvieron (2 o más veces)",
  INACTIVOS: "Hace rato que no vienen",
  POR_VENCER: "Con premio por vencer",
};

export interface CustomersPreset {
  filter: CustomerFilter;
  promoId: string;
  range: Range;
}

export function CustomersTab({ preset }: { preset: CustomersPreset }) {
  const [filter, setFilter] = useState(preset.filter);
  const [promoId, setPromoId] = useState(preset.promoId);
  const [days, setDays] = useState("30");
  const [offset, setOffset] = useState(0);
  const [range, setRange] = useState(preset.range);
  // Sin reportes no hay pestaña Resumen: las fechas se eligen acá.
  const hasSummary = useCan()("REPORTES_VER");
  const byRange = filter === "VISITARON" || filter === "VUELVEN";
  const byDays = filter === "INACTIVOS" || filter === "POR_VENCER";
  const query = useLoyaltyCustomers({
    filter,
    limit: PAGE_SIZE,
    offset,
    ...(promoId ? { promo_id: promoId } : {}),
    ...(byRange ? range : {}),
    ...(byDays && +days >= 1 ? { days: Math.min(+days, 3650) } : {}),
  });
  const data = query.data;
  if (data && !query.isPlaceholderData && offset > 0 && offset >= data.total) {
    setOffset(Math.max(0, offset - PAGE_SIZE));
  }

  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-end gap-3">
        <div className="space-y-1">
          <Label htmlFor="fc-filtro">Mostrar</Label>
          <NativeSelect
            id="fc-filtro"
            value={filter}
            onChange={(e) => {
              setFilter(e.target.value as CustomerFilter);
              setOffset(0);
            }}
          >
            {Object.entries(CUSTOMER_FILTERS).map(([value, label]) => (
              <option key={value} value={value}>
                {label}
              </option>
            ))}
          </NativeSelect>
        </div>
        <PromoFilter
          value={promoId}
          onChange={(id) => {
            setPromoId(id);
            setOffset(0);
          }}
        />
        {byDays && (
          <div className="space-y-1">
            <Label htmlFor="fc-dias">Días</Label>
            <Input
              id="fc-dias"
              inputMode="numeric"
              value={days}
              onChange={(e) => {
                setDays(e.target.value.replace(/\D/g, ""));
                setOffset(0);
              }}
            />
          </div>
        )}
      </div>
      {byRange && hasSummary && (
        <p className="text-xs text-muted-foreground">
          Del {formatDay(range.from)} al {formatDay(range.to)} (las fechas se cambian en Resumen).
        </p>
      )}
      {byRange && !hasSummary && (
        <div className="flex flex-wrap items-end gap-3">
          {(["from", "to"] as const).map((edge) => (
            <div key={edge} className="space-y-1">
              <Label htmlFor={`fc-${edge}`}>{edge === "from" ? "Desde" : "Hasta"}</Label>
              <Input
                id={`fc-${edge}`}
                type="date"
                value={range[edge]}
                onChange={(e) => {
                  if (!e.target.value) return;
                  setRange({ ...range, [edge]: e.target.value });
                  setOffset(0);
                }}
              />
            </div>
          ))}
        </div>
      )}
      {query.isError && (
        <p role="alert" className="text-sm text-destructive">
          {loyaltyError(query.error)}
        </p>
      )}
      {query.isLoading && <p className="text-sm text-muted-foreground">Cargando…</p>}
      {data && data.total === 0 && (
        <p className="text-sm text-muted-foreground">No hay clientes en esta lista.</p>
      )}
      {data && data.items.length > 0 && (
        <ul className="space-y-2" aria-label="Clientes">
          {data.items.map((c) => (
            <li key={c.customer_id} className="rounded-xl border bg-card p-3 text-sm">
              <Link
                href={`/clientes/${c.customer_id}`}
                className="inline-flex min-h-touch items-center font-semibold underline"
              >
                {c.name}
              </Link>
              {c.cards.map((card) => (
                <p key={card.card_id}>
                  {card.promo_name}: {progressLabel(card)}
                </p>
              ))}
              <p className="text-muted-foreground">
                Premios disponibles: {c.available_rewards}
                {c.last_visit ? ` · Última visita ${formatDay(c.last_visit)}` : ""}
              </p>
            </li>
          ))}
        </ul>
      )}
      {data && (
        <Pager
          total={data.total}
          limit={PAGE_SIZE}
          offset={offset}
          shown={data.items.length}
          onOffset={setOffset}
        />
      )}
    </div>
  );
}
