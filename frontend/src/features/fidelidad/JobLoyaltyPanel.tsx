"use client";

import { useEffect, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { operacionKeys } from "@/features/operacion/queries";
import { TOUCH_TARGET } from "@/features/operacion/touch";
import type { Job } from "@/features/operacion/types";
import { shortHash, useStableKey } from "@/features/operacion/useStableKey";
import { ReasonDialog } from "@/features/turnos/ReasonDialog";
import { useOnlineStatus } from "@/hooks/useOfflineSubmit";
import { useCan, useIsOwner } from "@/hooks/usePermission";
import { formatARS } from "@/lib/money";
import { CustomerPicker } from "./CustomerPicker";
import { issuedLabel, loyaltyError, rewardLabel } from "./format";
import { useCustomerLoyalty, useRefreshLoyalty } from "./queries";
import { applyReward, assignCustomer, removeReward } from "./service";
import { useAllServices } from "./useAllServices";

/** Estados del trabajo en los que todavía se puede canjear (contrato §1.4). */
const REDEEMABLE = ["PRESENTE", "EN_PROCESO", "FINALIZADO"];
const CHARGED = ["COBRADO", "RETIRADO"];

interface Run {
  busy: boolean;
  error: string | null;
  /** `null` si salió bien; si no, el motivo. */
  run: (action: () => Promise<Job>) => Promise<string | null>;
}

/** Acción en línea sobre el job: deja su respuesta en la caché y relee lo que cambió. */
function useJobAction(jobId: string): Run {
  const queryClient = useQueryClient();
  const refreshLoyalty = useRefreshLoyalty();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  async function run(action: () => Promise<Job>) {
    setBusy(true);
    setError(null);
    try {
      queryClient.setQueryData(operacionKeys.job(jobId), await action());
      await Promise.all([
        queryClient.invalidateQueries({ queryKey: operacionKeys.all }),
        refreshLoyalty(),
      ]);
      return null;
    } catch (e) {
      const message = loyaltyError(e);
      setError(message);
      // La pantalla puede estar vieja (cobrado desde otro teléfono): se relee el trabajo. Se espera:
      // hasta entonces el importe a cobrar no es de fiar.
      await queryClient.invalidateQueries({ queryKey: operacionKeys.job(jobId) });
      return message;
    } finally {
      setBusy(false);
    }
  }
  return { busy, error, run };
}

/** Poner (o corregir) el cliente del trabajo para que sume. Cambiarlo es del dueño, con motivo. */
function AssignCustomer({ job, blocked, action }: { job: Job; blocked: boolean; action: Run }) {
  const can = useCan();
  const [open, setOpen] = useState(false);
  const [name, setName] = useState("");
  const [phone, setPhone] = useState("");
  const [reason, setReason] = useState("");
  const { key, renew } = useStableKey("cliente");
  const changing = job.customer !== null;
  const disabled = blocked || action.busy || (changing && !reason.trim());

  async function send(who: { customer_id: string } | { name?: string; phone?: string }) {
    const body = {
      ...who,
      ...(changing ? { reason: reason.trim() } : {}),
      whatsapp_consent: false, // la casilla llega en 7C.4b
    };
    const failed = await action.run(() =>
      assignCustomer(job.id, body, `${key}:${shortHash(JSON.stringify(body))}`),
    );
    if (!failed) {
      renew();
      setOpen(false);
    }
  }

  if (!open) {
    return (
      <Button
        type="button"
        variant="outline"
        className={TOUCH_TARGET}
        onClick={() => setOpen(true)}
      >
        {changing ? "Cambiar cliente" : "Asignar cliente"}
      </Button>
    );
  }
  return (
    <div className="space-y-3 rounded-xl border bg-card p-3">
      {changing && (
        <div className="space-y-1">
          <Label htmlFor="ac-motivo">Motivo del cambio</Label>
          <Input id="ac-motivo" value={reason} onChange={(e) => setReason(e.target.value)} />
          {!reason.trim() && (
            <p className="text-xs text-muted-foreground">Escribí el motivo antes de elegir.</p>
          )}
        </div>
      )}
      {can("CLIENTES_VER") && (
        <CustomerPicker
          selected={null}
          onPick={(id) => {
            if (!disabled) void send({ customer_id: id });
          }}
          onClear={() => undefined}
        />
      )}
      <p className="text-sm font-medium">O cargalo con nombre y teléfono</p>
      <div className="space-y-1">
        <Label htmlFor="ac-nombre">Nombre</Label>
        <Input id="ac-nombre" value={name} onChange={(e) => setName(e.target.value)} />
      </div>
      <div className="space-y-1">
        <Label htmlFor="ac-tel">Teléfono</Label>
        <Input id="ac-tel" type="tel" value={phone} onChange={(e) => setPhone(e.target.value)} />
      </div>
      <div className="flex gap-2">
        <Button
          type="button"
          disabled={disabled || !(name.trim() || phone.trim())}
          onClick={() =>
            void send({
              ...(name.trim() ? { name: name.trim() } : {}),
              ...(phone.trim() ? { phone: phone.trim() } : {}),
            })
          }
        >
          Guardar cliente
        </Button>
        <Button type="button" variant="outline" onClick={() => setOpen(false)}>
          Cancelar
        </Button>
      </div>
    </div>
  );
}

/** Canjear un premio del cliente o un código dictado. */
function Redeem({ job, blocked, action }: { job: Job; blocked: boolean; action: Run }) {
  const can = useCan();
  const [code, setCode] = useState("");
  const { key, renew } = useStableKey("canje");
  const services = useAllServices();
  const serviceName = (id: string) => services.find((s) => s.id === id)?.name;
  const customerId = can("CLIENTES_VER") ? (job.customer?.id ?? null) : null;
  const loyalty = useCustomerLoyalty(customerId);
  const available =
    loyalty.data?.rewards.filter((r) => r.status === "DISPONIBLE" && !r.expired) ?? [];

  async function redeem(choice: { code: string } | { reward_id: string }) {
    const failed = await action.run(() =>
      applyReward(job.id, choice, `${key}:${shortHash(JSON.stringify(choice))}`),
    );
    if (!failed) {
      renew();
      setCode("");
    }
  }

  return (
    <div className="space-y-2">
      {available.map((r) => (
        <Button
          key={r.id}
          type="button"
          variant="outline"
          className="h-auto min-h-touch w-full justify-start whitespace-normal text-left"
          disabled={blocked || action.busy}
          onClick={() => void redeem({ reward_id: r.id })}
        >
          Canjear: {issuedLabel(r, serviceName)} ({r.code})
        </Button>
      ))}
      <div className="flex items-end gap-2">
        <div className="flex-1 space-y-1">
          <Label htmlFor="cj-codigo">Código de premio o vale</Label>
          <Input
            id="cj-codigo"
            autoComplete="off"
            maxLength={20}
            value={code}
            onChange={(e) => setCode(e.target.value.toUpperCase())}
          />
        </div>
        <Button
          type="button"
          disabled={blocked || action.busy || !code.trim()}
          onClick={() => void redeem({ code: code.trim() })}
        >
          Canjear
        </Button>
      </div>
    </div>
  );
}

/**
 * Cliente y premio del trabajo (FASE-7C-CONTRATO §7). Nada de esto va por la cola offline: el canje
 * necesita señal (D7C-10), y tampoco se toca mientras el trabajo tenga acciones sin enviar.
 */
export function JobLoyaltyPanel({
  job,
  hasPending,
  onBusyChange,
}: {
  job: Job;
  hasPending: boolean;
  /** Mientras algo de acá está en camino, el saldo puede cambiar: el cobro espera. */
  onBusyChange?: (busy: boolean) => void;
}) {
  const can = useCan();
  const isOwner = useIsOwner();
  const online = useOnlineStatus();
  const action = useJobAction(job.id);
  const { key, renew } = useStableKey("quitar-premio");
  const [removing, setRemoving] = useState(false);
  const services = useAllServices();
  const serviceName = (id: string) => services.find((s) => s.id === id)?.name;
  // Un premio que se puso o se quitó hace que «quitar» sea otra acción, no un reintento, y deja sin
  // sentido el diálogo que estuviera abierto.
  useEffect(() => {
    renew();
    setRemoving(false);
  }, [renew, job.reward?.id]);
  // Sin señal no se traba el cobro: va por la cola offline y la relectura puede tardar en volver.
  useEffect(() => onBusyChange?.(action.busy && online), [onBusyChange, action.busy, online]);

  if (job.status === "CANCELADO_DEMORA") return null;
  // Pagado por completo cuenta como cobrado, aunque el auto siga en el local (contrato §1.4).
  const charged =
    CHARGED.includes(job.status) || (job.total_cents > 0 && job.balance_due_cents <= 0);
  const canAssign = can("JOBS_OPERAR") && (job.customer === null || isOwner);
  // Cobrado y con deuda: el dueño puede reponer un premio quitado (contrato §1.4).
  const canRedeem =
    can("COBROS_REGISTRAR") &&
    !job.reward &&
    (REDEEMABLE.includes(job.status) ||
      (isOwner && CHARGED.includes(job.status) && job.balance_due_cents > 0));
  const canRemove = job.reward !== null && (charged ? isOwner : can("COBROS_REGISTRAR"));
  if (!canAssign && !canRedeem && !job.reward) return null;
  const blocked = !online || hasPending;
  // Un premio escrito no descuenta plata: ahí no queda ninguna deuda.
  const debt =
    job.reward && job.reward_discount_cents > 0
      ? `: el descuento se deshace y queda una deuda de ${formatARS(job.reward_discount_cents)}`
      : "";
  const debtWarning = `El trabajo ya está pagado${debt}. Escribí el motivo.`;

  /** Sin motivo mientras no esté pagado; después el servidor lo exige. */
  async function remove(reason: string | null) {
    const failed = await action.run(() => removeReward(job.id, reason, key));
    if (!failed) renew();
    return failed;
  }

  return (
    <section aria-labelledby="reward-title" className="space-y-3">
      <h2 id="reward-title" className="text-lg font-semibold">
        Fidelidad
      </h2>
      {blocked && (
        <p role="status" className="text-xs text-muted-foreground">
          {online
            ? "Esperá a que se envíe lo pendiente para canjear."
            : "Sin conexión: el canje necesita señal."}
        </p>
      )}
      {job.reward && (
        <div className="space-y-2 rounded-xl border bg-card p-3 text-sm">
          <p className="font-semibold">
            Premio: {rewardLabel({ ...job.reward, reward_kind: job.reward.kind }, serviceName)}
          </p>
          <p>
            <span className="font-mono">{job.reward.code}</span> · Descuenta{" "}
            {formatARS(job.reward_discount_cents)}
          </p>
          {canRemove && (
            <Button
              type="button"
              variant="outline"
              disabled={blocked || action.busy}
              onClick={() => (charged ? setRemoving(true) : void remove(null))}
            >
              Quitar premio
            </Button>
          )}
        </div>
      )}
      {canRedeem && <Redeem job={job} blocked={blocked} action={action} />}
      {canAssign && (
        // Si el cliente cambió, el formulario arranca de cero: otra clave, nada a medio mandar.
        <AssignCustomer
          key={job.customer?.id ?? "sin-cliente"}
          job={job}
          blocked={blocked}
          action={action}
        />
      )}
      {action.error && (
        <p role="alert" className="text-sm text-destructive">
          {action.error}
        </p>
      )}
      <ReasonDialog
        open={removing}
        onOpenChange={setRemoving}
        title="Quitar premio"
        description={debtWarning}
        label="Motivo"
        confirmLabel="Quitar premio"
        variant="destructive"
        onSubmit={async (reason) => {
          const failed = await remove(reason);
          if (failed) throw new Error(failed);
        }}
      />
    </section>
  );
}
