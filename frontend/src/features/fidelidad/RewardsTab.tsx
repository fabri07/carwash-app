"use client";

import { useState } from "react";
import { Gift } from "lucide-react";

import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Label } from "@/components/ui/label";
import { NativeSelect } from "@/components/ui/native-select";
import { Pager } from "@/features/clientes/Pager";
import { shortHash, useStableKey } from "@/features/operacion/useStableKey";
import { ReasonDialog } from "@/features/turnos/ReasonDialog";
import { useIsOwner } from "@/hooks/usePermission";
import { FormSubmitError } from "@/lib/errors";
import { formatARS } from "@/lib/money";
import { toast } from "@/stores/toastStore";
import { formatDay, issuedLabel, loyaltyError, once, rewardState } from "./format";
import { GrantRewardForm } from "./GrantRewardForm";
import { PromoFilter } from "./PromoFilter";
import { PAGE_SIZE, useRefreshLoyalty, useRewards } from "./queries";
import { toGrant, type GrantInput } from "./schemas";
import { grantReward, voidReward, type Range } from "./service";
import type { Reward, RewardFilter } from "./types";
import { useAllServices } from "./useAllServices";

const FILTERS: Record<RewardFilter, string> = {
  DISPONIBLE: "Disponibles",
  CANJEADO: "Canjeados",
  VENCIDO: "Vencidos",
  ANULADO: "Anulados",
};

export interface RewardsPreset {
  status: RewardFilter | "";
  promoId: string;
  /** Solo cuando se llega desde un número del Resumen que es del período. */
  range: Range | null;
}

/** El botón «Regalar» con su diálogo; también lo usa la ficha del cliente. */
export function GrantReward({ customerId }: { customerId?: string }) {
  const [open, setOpen] = useState(false);
  const { key, renew } = useStableKey("regalo");
  const refresh = useRefreshLoyalty();

  async function save(values: GrantInput) {
    try {
      const body = toGrant(values);
      // La clave cambia con los datos: corregir y reintentar no se toma por un reenvío.
      const reward = await once(grantReward(body, `${key}:${shortHash(JSON.stringify(body))}`));
      toast.success(
        reward ? `Premio creado. Código ${reward.code}.` : "El premio ya estaba creado.",
      );
    } catch (e) {
      throw new FormSubmitError({ field: null, message: loyaltyError(e) });
    }
    renew();
    await refresh();
    setOpen(false);
  }

  return (
    <>
      <Button type="button" variant="outline" onClick={() => setOpen(true)}>
        <Gift aria-hidden="true" />
        Regalar premio
      </Button>
      <Dialog open={open} onOpenChange={setOpen}>
        <DialogContent className="max-h-[90vh] overflow-y-auto">
          <DialogHeader>
            <DialogTitle>Regalar premio</DialogTitle>
            <DialogDescription>A un cliente, o un vale para canjear con código.</DialogDescription>
          </DialogHeader>
          <GrantRewardForm
            customerId={customerId}
            onSubmit={save}
            onCancel={() => setOpen(false)}
          />
        </DialogContent>
      </Dialog>
    </>
  );
}

/** «Anular premio», con motivo. Solo dueño. */
export function VoidReward({ reward }: { reward: Reward }) {
  const [open, setOpen] = useState(false);
  const { key, renew } = useStableKey("anular-premio");
  const refresh = useRefreshLoyalty();
  return (
    <>
      <Button
        type="button"
        variant="outline"
        aria-label={`Anular ${reward.code}`}
        onClick={() => setOpen(true)}
      >
        Anular
      </Button>
      <ReasonDialog
        open={open}
        onOpenChange={setOpen}
        title="Anular premio"
        description="El premio deja de poder canjearse. Escribí el motivo."
        label="Motivo"
        confirmLabel="Anular premio"
        variant="destructive"
        onSubmit={async (reason) => {
          try {
            await once(voidReward(reward.id, reason, key));
          } catch (e) {
            throw new Error(loyaltyError(e));
          }
          renew();
          await refresh();
        }}
      />
    </>
  );
}

export function RewardsTab({ preset }: { preset: RewardsPreset }) {
  const isOwner = useIsOwner();
  const [status, setStatus] = useState(preset.status);
  const [promoId, setPromoId] = useState(preset.promoId);
  const [range, setRange] = useState(preset.range);
  const [offset, setOffset] = useState(0);
  const services = useAllServices();
  const serviceName = (id: string) => services.find((s) => s.id === id)?.name;
  const query = useRewards({
    limit: PAGE_SIZE,
    offset,
    ...(status ? { status } : {}),
    ...(promoId ? { promo_id: promoId } : {}),
    ...(range ?? {}),
  });
  const data = query.data;
  if (data && !query.isPlaceholderData && offset > 0 && offset >= data.total) {
    setOffset(Math.max(0, offset - PAGE_SIZE));
  }

  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-end gap-3">
        <div className="space-y-1">
          <Label htmlFor="fp-estado">Estado</Label>
          <NativeSelect
            id="fp-estado"
            value={status}
            onChange={(e) => {
              setStatus(e.target.value as RewardFilter | "");
              setRange(null);
              setOffset(0);
            }}
          >
            <option value="">Todos</option>
            {Object.entries(FILTERS).map(([value, label]) => (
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
        {isOwner && <GrantReward />}
      </div>
      {range && (
        <p className="text-xs text-muted-foreground">
          Del {formatDay(range.from)} al {formatDay(range.to)}.
        </p>
      )}
      {query.isError && (
        <p role="alert" className="text-sm text-destructive">
          {loyaltyError(query.error)}
        </p>
      )}
      {query.isLoading && <p className="text-sm text-muted-foreground">Cargando…</p>}
      {data && data.total === 0 && (
        <p className="text-sm text-muted-foreground">No hay premios en esta lista.</p>
      )}
      {data && data.items.length > 0 && (
        <ul className="space-y-2" aria-label="Premios">
          {data.items.map((r) => (
            <li key={r.id} className="space-y-1 rounded-xl border bg-card p-3 text-sm">
              <p className="font-semibold">{issuedLabel(r, serviceName)}</p>
              <p>
                <span className="font-mono">{r.code}</span> · {rewardState(r)}
                {r.transferable ? " · Vale" : ""}
                {r.origin === "SORTEO" ? " · Sorteo" : ""}
              </p>
              <p className="text-muted-foreground">
                {r.customer_name ?? "Sin cliente"}
                {r.expires_on ? ` · Vence ${formatDay(r.expires_on)}` : ""}
                {r.discount_cents > 0 ? ` · Descontó ${formatARS(r.discount_cents)}` : ""}
              </p>
              {isOwner && r.status === "DISPONIBLE" && <VoidReward reward={r} />}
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
