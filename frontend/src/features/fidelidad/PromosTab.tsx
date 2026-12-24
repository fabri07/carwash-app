"use client";

import { useState } from "react";
import { Plus } from "lucide-react";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Pager } from "@/features/clientes/Pager";
import { FormSubmitError } from "@/lib/errors";
import { formatARS } from "@/lib/money";
import { toast } from "@/stores/toastStore";
import { loyaltyError, rewardLabel, once } from "./format";
import { shortHash } from "@/features/operacion/useStableKey";
import { PromoForm } from "./PromoForm";
import { PAGE_SIZE, usePromos, useRefreshLoyalty } from "./queries";
import { toPromoCreate, toPromoPatch, type PromoInput } from "./schemas";
import { createPromo, deletePromo, setPromoActive, updatePromo } from "./service";
import type { Promo } from "./types";
import { useAllServices } from "./useAllServices";

type Open =
  | { kind: "create"; key: string }
  | { kind: "edit"; promo: Promo }
  | { kind: "delete"; promo: Promo }
  | null;

export function PromosTab() {
  const [offset, setOffset] = useState(0);
  const [open, setOpen] = useState<Open>(null);
  const [busy, setBusy] = useState(false);
  const promos = usePromos(offset, PAGE_SIZE);
  const services = useAllServices();
  const refresh = useRefreshLoyalty();
  const serviceName = (id: string) => services.find((s) => s.id === id)?.name;

  async function save(values: PromoInput) {
    try {
      if (open?.kind === "edit") await updatePromo(open.promo.id, toPromoPatch(values));
      else if (open?.kind === "create") {
        const body = toPromoCreate(values);
        await once(createPromo(body, `${open.key}:${shortHash(JSON.stringify(body))}`));
      }
    } catch (e) {
      throw new FormSubmitError({ field: null, message: loyaltyError(e) });
    }
    await refresh();
    setOpen(null);
    toast.success("Promo guardada.");
  }

  async function toggle(promo: Promo) {
    setBusy(true);
    try {
      await setPromoActive(promo.id, !promo.active);
      await refresh();
    } catch (e) {
      toast.error(loyaltyError(e));
    } finally {
      setBusy(false);
    }
  }

  async function remove(promo: Promo) {
    try {
      await deletePromo(promo.id);
    } catch (e) {
      throw new Error(loyaltyError(e));
    }
    await refresh();
    toast.success("Promo eliminada.");
  }

  const data = promos.data;
  if (data && !promos.isPlaceholderData && offset > 0 && offset >= data.total) {
    setOffset(Math.max(0, offset - PAGE_SIZE));
  }
  return (
    <div className="space-y-3">
      <Button type="button" onClick={() => setOpen({ kind: "create", key: crypto.randomUUID() })}>
        <Plus aria-hidden="true" />
        Nueva promo
      </Button>
      {promos.isError && (
        <p role="alert" className="text-sm text-destructive">
          {loyaltyError(promos.error)}
        </p>
      )}
      {promos.isLoading && <p className="text-sm text-muted-foreground">Cargando…</p>}
      {data && data.total === 0 && (
        <p className="rounded-xl border bg-card p-4 text-sm text-muted-foreground">
          Todavía no hay promos. Una puede ser «4 lavados y el quinto gratis».
        </p>
      )}
      {data && data.items.length > 0 && (
        <ul className="space-y-2" aria-label="Promos">
          {data.items.map((p) => (
            <li key={p.id} className="space-y-2 rounded-xl border bg-card p-3">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <p className="font-semibold">{p.name}</p>
                <Badge variant={p.active ? "default" : "secondary"}>
                  {p.active ? "Activa" : "Apagada"}
                </Badge>
              </div>
              <p className="text-sm text-muted-foreground">
                {p.earn_type === "VISITAS"
                  ? `${p.rule.threshold} visitas`
                  : `${formatARS(p.rule.threshold)} gastados`}
                {" → "}
                {rewardLabel(p.rule, serviceName)}
              </p>
              <div className="flex flex-wrap gap-2">
                <Button
                  type="button"
                  variant="outline"
                  aria-label={`Editar ${p.name}`}
                  onClick={() => setOpen({ kind: "edit", promo: p })}
                >
                  Editar
                </Button>
                <Button
                  type="button"
                  variant="outline"
                  aria-label={`${p.active ? "Apagar" : "Activar"} ${p.name}`}
                  disabled={busy}
                  onClick={() => toggle(p)}
                >
                  {p.active ? "Apagar" : "Activar"}
                </Button>
                <Button
                  type="button"
                  variant="ghost"
                  aria-label={`Eliminar ${p.name}`}
                  onClick={() => setOpen({ kind: "delete", promo: p })}
                >
                  Eliminar
                </Button>
              </div>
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

      <Dialog
        open={open?.kind === "create" || open?.kind === "edit"}
        onOpenChange={(o) => !o && setOpen(null)}
      >
        <DialogContent className="max-h-[90vh] overflow-y-auto">
          {(open?.kind === "create" || open?.kind === "edit") && (
            <>
              <DialogHeader>
                <DialogTitle>
                  {open.kind === "edit" ? `Editar ${open.promo.name}` : "Nueva promo"}
                </DialogTitle>
                <DialogDescription>
                  Las tarjetas ya empezadas y los premios ganados no cambian.
                </DialogDescription>
              </DialogHeader>
              <PromoForm
                promo={open.kind === "edit" ? open.promo : undefined}
                onSubmit={save}
                onCancel={() => setOpen(null)}
              />
            </>
          )}
        </DialogContent>
      </Dialog>

      <ConfirmDialog
        open={open?.kind === "delete"}
        onOpenChange={(o) => !o && setOpen(null)}
        title={open?.kind === "delete" ? `¿Eliminar ${open.promo.name}?` : ""}
        description={
          open?.kind === "delete"
            ? `Se descartan ${open.promo.open_cards} tarjetas a medias. Los premios ya ganados siguen valiendo.`
            : ""
        }
        confirmLabel="Eliminar"
        variant="destructive"
        onConfirm={() => (open?.kind === "delete" ? remove(open.promo) : undefined)}
      />
    </div>
  );
}
