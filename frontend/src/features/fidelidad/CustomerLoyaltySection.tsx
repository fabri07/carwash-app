"use client";

import { useState } from "react";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { NativeSelect } from "@/components/ui/native-select";
import { shortHash, useStableKey } from "@/features/operacion/useStableKey";
import { useIsOwner } from "@/hooks/usePermission";
import { parseARS } from "@/lib/money";
import { toast } from "@/stores/toastStore";
import { formatDay, issuedLabel, loyaltyError, progressLabel, rewardState, once } from "./format";
import { useCustomerLoyalty, usePromos, useRefreshLoyalty } from "./queries";
import { GrantReward, VoidReward } from "./RewardsTab";
import { adjustStamps, recalculateStamps } from "./service";
import type { Card } from "./types";
import { useAllServices } from "./useAllServices";

/** «3» visitas o «20.000» pesos (con «-» adelante para quitar) → el `delta` que viaja; `null` si no se lee. */
export function parseDelta(text: string, money: boolean): number | null {
  const clean = text.trim();
  const negative = clean.startsWith("-");
  const abs = negative ? clean.slice(1) : clean;
  const n = money ? parseARS(abs) : /^\d{1,4}$/.test(abs) ? Number(abs) : null;
  if (!n) return null;
  return negative ? -n : n;
}

/** Cargar o quitar sellos a mano (las tarjetas de papel), con motivo. Solo dueño. */
function AdjustStamps({ customerId }: { customerId: string }) {
  const [open, setOpen] = useState(false);
  const [promoId, setPromoId] = useState("");
  const [text, setText] = useState("");
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const promos = usePromos();
  const { key, renew } = useStableKey("sellos");
  const refresh = useRefreshLoyalty();
  const promo = promos.data?.items.find((p) => p.id === promoId);
  const money = promo?.earn_type === "GASTO";
  const delta = parseDelta(text, money);

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    if (!promo || delta === null || !reason.trim()) return;
    setBusy(true);
    setError(null);
    try {
      const body = { promo_id: promoId, delta, reason: reason.trim() };
      await once(adjustStamps(customerId, body, `${key}:${shortHash(JSON.stringify(body))}`));
      renew();
      await refresh();
      setOpen(false);
      setText("");
      setReason("");
      toast.success("Sellos cargados.");
    } catch (err) {
      setError(loyaltyError(err));
    } finally {
      setBusy(false);
    }
  }

  return (
    <>
      <Button type="button" variant="outline" onClick={() => setOpen(true)}>
        Cargar sellos
      </Button>
      <Dialog open={open} onOpenChange={setOpen}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>Cargar sellos a mano</DialogTitle>
            <DialogDescription>
              Para pasar una tarjeta de papel o corregir. Con «-» adelante se quitan.
            </DialogDescription>
          </DialogHeader>
          <form onSubmit={(e) => void submit(e)} className="space-y-3">
            <div className="space-y-1">
              <Label htmlFor="aj-promo">Promo</Label>
              <NativeSelect
                id="aj-promo"
                value={promoId}
                onChange={(e) => setPromoId(e.target.value)}
              >
                <option value="">Elegí una promo</option>
                {promos.data?.items.map((p) => (
                  <option key={p.id} value={p.id}>
                    {p.name}
                  </option>
                ))}
              </NativeSelect>
            </div>
            <div className="space-y-1">
              <Label htmlFor="aj-cuanto">{money ? "Plata" : "Visitas"}</Label>
              <Input
                id="aj-cuanto"
                inputMode="text"
                value={text}
                onChange={(e) => setText(e.target.value)}
              />
            </div>
            <div className="space-y-1">
              <Label htmlFor="aj-motivo">Motivo</Label>
              <Input
                id="aj-motivo"
                maxLength={200}
                value={reason}
                onChange={(e) => setReason(e.target.value)}
              />
            </div>
            {error && (
              <p role="alert" className="text-sm font-medium text-destructive">
                {error}
              </p>
            )}
            <Button type="submit" disabled={busy || !promo || delta === null || !reason.trim()}>
              Guardar
            </Button>
          </form>
        </DialogContent>
      </Dialog>
    </>
  );
}

function CardRow({ card }: { card: Card }) {
  const percent = Math.min(100, Math.round((card.progress / card.threshold) * 100));
  return (
    <li className="space-y-1 rounded-xl border bg-card p-3 text-sm">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <p className="font-semibold">{card.promo_name}</p>
        {card.completed && <Badge>Completa</Badge>}
        {card.expired && <Badge variant="secondary">Vencida</Badge>}
        {card.needs_review && <Badge variant="destructive">Revisar</Badge>}
      </div>
      <p>{progressLabel(card)}</p>
      <div aria-hidden="true" className="h-2 rounded-full bg-muted">
        <div className="h-2 rounded-full bg-primary" style={{ width: `${percent}%` }} />
      </div>
      {card.expires_on && !card.completed && (
        <p className="text-muted-foreground">Vence {formatDay(card.expires_on)}</p>
      )}
      {card.needs_review && (
        <p className="text-muted-foreground">
          Se corrigió un cobro y el premio de esta tarjeta ya se había usado.
        </p>
      )}
    </li>
  );
}

/** Tarjetas y premios en la ficha del cliente. Regalar, cargar sellos y recalcular son del dueño. */
export function CustomerLoyaltySection({ customerId }: { customerId: string }) {
  const isOwner = useIsOwner();
  const loyalty = useCustomerLoyalty(customerId);
  const services = useAllServices();
  const refresh = useRefreshLoyalty();
  const [busy, setBusy] = useState(false);
  const serviceName = (id: string) => services.find((s) => s.id === id)?.name;
  const data = loyalty.data;

  async function recalculate() {
    setBusy(true);
    try {
      await recalculateStamps(customerId);
      await refresh();
      toast.success("Tarjetas recalculadas.");
    } catch (e) {
      toast.error(loyaltyError(e));
    } finally {
      setBusy(false);
    }
  }

  return (
    <section aria-labelledby="loyalty-title" className="space-y-3">
      <h2 id="loyalty-title" className="text-lg font-semibold">
        Fidelidad
      </h2>
      {isOwner && (
        <div className="flex flex-wrap gap-2">
          <GrantReward customerId={customerId} />
          <AdjustStamps customerId={customerId} />
          <Button type="button" variant="ghost" disabled={busy} onClick={() => void recalculate()}>
            Recalcular
          </Button>
        </div>
      )}
      {loyalty.isError && (
        <p role="alert" className="text-sm text-destructive">
          {loyaltyError(loyalty.error)}
        </p>
      )}
      {loyalty.isLoading && <p className="text-sm text-muted-foreground">Cargando…</p>}
      {data && data.cards.length === 0 && data.rewards.length === 0 && (
        <p className="text-sm text-muted-foreground">Todavía no tiene tarjetas ni premios.</p>
      )}
      {data && data.cards.length > 0 && (
        <ul className="space-y-2" aria-label="Tarjetas">
          {data.cards.map((c) => (
            <CardRow key={c.card_id} card={c} />
          ))}
        </ul>
      )}
      {data && data.rewards.length > 0 && (
        <ul className="space-y-2" aria-label="Premios del cliente">
          {data.rewards.map((r) => (
            <li key={r.id} className="space-y-1 rounded-xl border bg-card p-3 text-sm">
              <p className="font-semibold">{issuedLabel(r, serviceName)}</p>
              <p>
                <span className="font-mono">{r.code}</span> · {rewardState(r)}
                {r.expires_on ? ` · Vence ${formatDay(r.expires_on)}` : ""}
              </p>
              {isOwner && r.status === "DISPONIBLE" && <VoidReward reward={r} />}
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}
