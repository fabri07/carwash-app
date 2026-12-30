"use client";

import { useState } from "react";
import { Plus } from "lucide-react";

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
import { shortHash } from "@/features/operacion/useStableKey";
import { FormSubmitError } from "@/lib/errors";
import { toast } from "@/stores/toastStore";
import { formatDay, loyaltyError, once, rewardLabel } from "./format";
import { PAGE_SIZE, useParticipants, useRaffles, useRefreshLoyalty } from "./queries";
import { RaffleForm } from "./RaffleForm";
import { toRaffle, type RaffleInput } from "./schemas";
import { createRaffle, deleteRaffle, drawRaffle } from "./service";
import type { Raffle } from "./types";
import { useAllServices } from "./useAllServices";

type Open =
  | { kind: "create"; key: string }
  | { kind: "draw"; raffle: Raffle; key: string }
  | { kind: "delete"; raffle: Raffle }
  | { kind: "entries"; raffle: Raffle }
  | null;

/** El primer día en que se puede sortear: el siguiente a «Hasta». */
function dayAfter(iso: string): string {
  const day = new Date(`${iso}T12:00:00Z`);
  day.setUTCDate(day.getUTCDate() + 1);
  return day.toISOString().slice(0, 10);
}

function Participants({ raffle }: { raffle: Raffle }) {
  const [offset, setOffset] = useState(0);
  const query = useParticipants(raffle.id, offset);
  const data = query.data;
  return (
    <div className="space-y-2">
      {query.isError && (
        <p role="alert" className="text-sm text-destructive">
          {loyaltyError(query.error)}
        </p>
      )}
      {query.isLoading && <p className="text-sm text-muted-foreground">Cargando…</p>}
      {data && data.total === 0 && (
        <p className="text-sm text-muted-foreground">
          Nadie llega a las visitas pedidas sin estar en mora.
        </p>
      )}
      {data && data.items.length > 0 && (
        <ul className="space-y-1 text-sm" aria-label="Participantes">
          {data.items.map((p) => (
            <li key={p.customer_id} className="flex justify-between gap-3">
              <span>{p.name}</span>
              <span className="text-muted-foreground">
                {p.visits} {p.visits === 1 ? "visita paga" : "visitas pagas"}
              </span>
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

export function RafflesTab({ today }: { today: string }) {
  const [offset, setOffset] = useState(0);
  const [open, setOpen] = useState<Open>(null);
  const raffles = useRaffles(offset);
  const services = useAllServices();
  const refresh = useRefreshLoyalty();
  const serviceName = (id: string) => services.find((s) => s.id === id)?.name;
  const close = () => setOpen(null);

  async function save(values: RaffleInput) {
    if (open?.kind !== "create") return;
    try {
      const body = toRaffle(values);
      await once(createRaffle(body, `${open.key}:${shortHash(JSON.stringify(body))}`));
    } catch (e) {
      throw new FormSubmitError({ field: null, message: loyaltyError(e) });
    }
    await refresh();
    close();
    toast.success("Sorteo creado.");
  }

  /** Aun si falla se relee: con la respuesta perdida, el sorteo puede haberse hecho igual. */
  async function act(action: () => Promise<unknown>) {
    try {
      await action();
    } catch (e) {
      throw new Error(loyaltyError(e));
    } finally {
      await refresh();
    }
  }

  const data = raffles.data;
  if (data && !raffles.isPlaceholderData && offset > 0 && offset >= data.total) {
    setOffset(Math.max(0, offset - PAGE_SIZE));
  }
  return (
    <div className="space-y-3">
      <Button type="button" onClick={() => setOpen({ kind: "create", key: crypto.randomUUID() })}>
        <Plus aria-hidden="true" />
        Nuevo sorteo
      </Button>
      {raffles.isError && (
        <p role="alert" className="text-sm text-destructive">
          {loyaltyError(raffles.error)}
        </p>
      )}
      {raffles.isLoading && <p className="text-sm text-muted-foreground">Cargando…</p>}
      {data && data.total === 0 && (
        <p className="rounded-xl border bg-card p-4 text-sm text-muted-foreground">
          Todavía no hay sorteos. Uno puede ser «entre los que vinieron 2 veces este mes».
        </p>
      )}
      {data && data.items.length > 0 && (
        <ul className="space-y-2" aria-label="Sorteos">
          {data.items.map((r) => (
            <li key={r.id} className="space-y-2 rounded-xl border bg-card p-3 text-sm">
              <p className="font-semibold">{r.name}</p>
              <p className="text-muted-foreground">
                Del {formatDay(r.date_from)} al {formatDay(r.date_to)} · {r.min_visits}{" "}
                {r.min_visits === 1 ? "visita paga" : "visitas pagas"} o más
                {" → "}
                {rewardLabel(r, serviceName)}
              </p>
              {r.drawn_at ? (
                <p>
                  Ganó {r.winner_name} · Código <span className="font-mono">{r.reward_code}</span>
                </p>
              ) : (
                today <= r.date_to && (
                  <p className="text-xs text-muted-foreground">
                    Se puede sortear a partir del {formatDay(dayAfter(r.date_to))}.
                  </p>
                )
              )}
              <div className="flex flex-wrap gap-2">
                <Button
                  type="button"
                  variant="outline"
                  aria-label={`Participantes de ${r.name}`}
                  onClick={() => setOpen({ kind: "entries", raffle: r })}
                >
                  Participantes
                </Button>
                {!r.drawn_at && (
                  <>
                    <Button
                      type="button"
                      aria-label={`Sortear ${r.name}`}
                      disabled={today <= r.date_to}
                      onClick={() => setOpen({ kind: "draw", raffle: r, key: crypto.randomUUID() })}
                    >
                      Sortear
                    </Button>
                    <Button
                      type="button"
                      variant="ghost"
                      aria-label={`Eliminar ${r.name}`}
                      onClick={() => setOpen({ kind: "delete", raffle: r })}
                    >
                      Eliminar
                    </Button>
                  </>
                )}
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

      <Dialog open={open?.kind === "create"} onOpenChange={(o) => !o && close()}>
        <DialogContent className="max-h-[90vh] overflow-y-auto">
          <DialogHeader>
            <DialogTitle>Nuevo sorteo</DialogTitle>
            <DialogDescription>Después no se puede editar.</DialogDescription>
          </DialogHeader>
          {open?.kind === "create" && <RaffleForm onSubmit={save} onCancel={close} />}
        </DialogContent>
      </Dialog>

      <Dialog open={open?.kind === "entries"} onOpenChange={(o) => !o && close()}>
        <DialogContent className="max-h-[90vh] overflow-y-auto">
          {open?.kind === "entries" && (
            <>
              <DialogHeader>
                <DialogTitle>{open.raffle.name}</DialogTitle>
                <DialogDescription>
                  {open.raffle.drawn_at
                    ? "Los que participaron del sorteo."
                    : "Los que participarían si se sorteara ahora. Quien retiró sin pagar o tiene un cobro anulado queda afuera."}
                </DialogDescription>
              </DialogHeader>
              <Participants raffle={open.raffle} />
            </>
          )}
        </DialogContent>
      </Dialog>

      <ConfirmDialog
        open={open?.kind === "draw"}
        onOpenChange={(o) => !o && close()}
        title={open?.kind === "draw" ? `¿Sortear ${open.raffle.name}?` : ""}
        description="Se elige un ganador y recibe el premio. No se puede repetir ni deshacer."
        confirmLabel="Sortear ahora"
        onConfirm={async () => {
          if (open?.kind !== "draw") return;
          await act(() => once(drawRaffle(open.raffle.id, open.key)));
        }}
      />
      <ConfirmDialog
        open={open?.kind === "delete"}
        onOpenChange={(o) => !o && close()}
        title={open?.kind === "delete" ? `¿Eliminar ${open.raffle.name}?` : ""}
        description="Todavía no se sorteó: nadie pierde un premio."
        confirmLabel="Eliminar sorteo"
        variant="destructive"
        onConfirm={async () => {
          if (open?.kind !== "delete") return;
          await act(() => deleteRaffle(open.raffle.id));
        }}
      />
    </div>
  );
}
