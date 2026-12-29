"use client";

import { useState } from "react";
import axios from "axios";
import Link from "next/link";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { JobLoyaltyPanel } from "@/features/fidelidad/JobLoyaltyPanel";
import { useCan } from "@/hooks/usePermission";
import { ReasonDialog } from "@/features/turnos/ReasonDialog";
import { formatARS } from "@/lib/money";
import { cn } from "@/lib/utils";
import { operacionErrorMessage } from "./errors";
import { Guard } from "./Guard";
import { JobTimeline } from "./JobTimeline";
import { applyPending, PENDING_PREFIX, tipsOf } from "./optimistic";
import { usePendingForJob } from "./pending";
import { DeliverPanel, PayPanel, TipPanel, type TipChoice } from "./PayPanel";
import { useNow } from "./useNow";
import { QueueBanner } from "./QueueBanner";
import { useBusinessTimeZone, useJob, usePaymentMethods } from "./queries";
import { JOB_STATUS } from "./status";
import { formatStamp } from "./time";
import { BIG_ACTION, TOUCH_TARGET } from "./touch";
import { useActionRunner } from "./useActionRunner";
import { KINDS } from "./useOperacionSubmit";

/** Cada cuánto se revisa si ya se cumplió la tolerancia (aparece "Cancelar por demora"). */
const TICK_MS = 5_000;

/**
 * `/operacion/{id}`: la pantalla operativa de un job (FASE-6-CONTRATO §4). Botones grandes, un
 * toque por paso: INICIAR, FINALIZAR, RETIRAR; COBRAR son dos (abrir y confirmar). Cada toque manda
 * su `Idempotency-Key` y la hora del toque (`occurred_at`) por la cola offline. Ver la pantalla pide
 * `AGENDA_VER`; los botones aparecen según `JOBS_OPERAR` y `COBROS_*`: el servidor decide igual.
 */
export function JobPageClient({ id }: { id: string }) {
  return (
    <Guard permission="AGENDA_VER" title="la operación">
      <JobScreen id={id} />
    </Guard>
  );
}

function JobScreen({ id }: { id: string }) {
  const can = useCan();
  const timeZone = useBusinessTimeZone();
  const jobQuery = useJob(id);
  const methods = usePaymentMethods();
  const { exec, busy, notice } = useActionRunner();
  const now = useNow(TICK_MS);
  const [paying, setPaying] = useState(false);
  const [delivering, setDelivering] = useState(false);
  const [tipping, setTipping] = useState(false);
  const [cancelling, setCancelling] = useState(false);
  const [voiding, setVoiding] = useState<string | null>(null);

  const [loyaltyBusy, setLoyaltyBusy] = useState(false);

  const pending = usePendingForJob(id);

  // Sin datos todavía: cargando, sin red (consulta pausada o error de red) o un 404/403 real.
  if (!jobQuery.data) {
    const status = axios.isAxiosError(jobQuery.error) ? jobQuery.error.response?.status : undefined;
    const notFound = status === 404 || status === 403;
    if (!notFound && jobQuery.isFetching && jobQuery.fetchStatus !== "paused") {
      return <p className="text-sm text-muted-foreground">Cargando…</p>;
    }
    return (
      <div className="space-y-3">
        <QueueBanner />
        <p role="alert" className="text-sm text-destructive">
          {notFound
            ? "No se encontró el trabajo. Puede que no exista o que no tengas acceso."
            : "Sin conexión: no se pudo cargar el trabajo. Lo que tocaste queda guardado en el teléfono."}{" "}
          <Link href="/agenda" className={cn(TOUCH_TARGET, "inline-flex items-center underline")}>
            Volver a la agenda
          </Link>
        </p>
        {!notFound && (
          <Button variant="outline" onClick={() => void jobQuery.refetch()}>
            Reintentar
          </Button>
        )}
      </div>
    );
  }
  // Sin saldo no hay cobro abierto: si no, quedan escondidos «Cobrar y entregar» y la propina.
  if (paying && jobQuery.data.balance_due_cents <= 0) setPaying(false);
  // El job del servidor más lo que sigue pendiente en la cola (se ve hasta que sincroniza).
  const { job, voidPending } = applyPending(jobQuery.data, pending);
  const stale = jobQuery.isError || jobQuery.fetchStatus === "paused";
  const status = JOB_STATUS[job.status];
  const canOperate = can("JOBS_OPERAR");
  const canCharge = can("COBROS_REGISTRAR");
  // Con un canje en camino el saldo puede cambiar: no se cobra hasta saber cuánto quedó.
  const chargeBusy = busy || loyaltyBusy;
  const canVoid = can("COBROS_ANULAR");
  const tips = tipsOf(job);
  const voidingTip = tips.some((t) => t.id === voiding);
  const finished =
    job.status === "FINALIZADO" || job.status === "COBRADO" || job.status === "RETIRADO";
  const canDeliver = job.status === "FINALIZADO" || job.status === "COBRADO";
  const methodsError = methods.isError && !methods.data;
  const delayDue =
    job.status === "PRESENTE" &&
    job.cancel_delay_from !== null &&
    now >= Date.parse(job.cancel_delay_from);

  /**
   * Manda una acción del job. `occurred_at` lo pone la cola al tocar; acá solo va lo necesario para
   * reenviar. Si queda en la cola, el estado pendiente se ve por `applyPending`.
   */
  function act(
    kind: (typeof KINDS)[keyof typeof KINDS],
    action: Parameters<typeof operacionErrorMessage>[1],
    dedupe: string,
    body: Record<string, unknown>,
  ) {
    return exec(kind, action, { jobId: id, body }, `${dedupe}:${id}`);
  }

  const start = () => void act(KINDS.start, "start", "iniciar", {});
  const finish = () => void act(KINDS.finish, "finish", "finalizar", {});
  const pickUp = () => void act(KINDS.pickUp, "pickUp", "retirar", {});
  const pay = async (methodId: string, amountCents: number | undefined) => {
    // N = cobros del servidor + pendientes: un doble toque comparte N, el segundo cobro legítimo no.
    const out = await act(KINDS.pay, "pay", `cobrar#${job.payments.length}`, {
      payment_method_id: methodId,
      ...(amountCents ? { amount_cents: amountCents } : {}),
    });
    if (out && out.status !== "error") setPaying(false);
  };

  const deliver = async (methodId: string, tip: TipChoice | undefined) => {
    // Una sola clave por job: el servidor deriva `:saldo`, `:tip` y `:pickup` de la del llamador.
    const out = await act(KINDS.chargeDeliver, "chargeDeliver", "cobrar-entregar", {
      payment_method_id: methodId,
      ...(tip ? { tip: { amount_cents: tip.amountCents, payment_method_id: tip.methodId } } : {}),
    });
    if (out && out.status !== "error") setDelivering(false);
  };
  const leaveTip = async (tip: TipChoice) => {
    // N = propinas ya cargadas: un doble toque comparte N, una segunda propina legítima no.
    const out = await act(KINDS.tip, "tip", `propina#${tips.length}`, {
      amount_cents: tip.amountCents,
      payment_method_id: tip.methodId,
    });
    if (out && out.status !== "error") setTipping(false);
  };

  return (
    <section aria-labelledby="job-title" className="space-y-5">
      <div className="space-y-1">
        <Link
          href="/agenda"
          className={cn(TOUCH_TARGET, "inline-flex items-center text-sm underline")}
        >
          ← Agenda
        </Link>
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h1 id="job-title" className="text-2xl font-semibold">
            {job.customer?.name ?? "Sin nombre"}
            {job.vehicle_plate ? ` · ${job.vehicle_plate}` : ""}
          </h1>
          <Badge className={status.tone}>{status.label}</Badge>
        </div>
        <p className="text-sm text-muted-foreground">
          {job.services.map((s) => s.name).join(" + ") || "Sin servicio"}
        </p>
        <p className="text-sm text-muted-foreground">
          Llegó {formatStamp(job.arrived_at, timeZone)}
          {job.scheduled_at
            ? ` · Turno ${formatStamp(job.scheduled_at, timeZone)}`
            : " · Sin turno"}
        </p>
        <p className="text-lg font-semibold">
          Total {formatARS(job.total_cents)}
          {job.balance_due_cents > 0 ? (
            <span className="ml-2 text-destructive">Debe {formatARS(job.balance_due_cents)}</span>
          ) : (
            <span className="ml-2 text-green-700">Pagado</span>
          )}
        </p>
      </div>

      <QueueBanner />

      {stale && (
        <p role="status" className="text-xs text-muted-foreground">
          Sin conexión: se muestran los últimos datos que tenías.
        </p>
      )}

      {notice && (
        <p
          role={notice.tone === "error" ? "alert" : "status"}
          className={cn(
            "rounded-md border p-3 text-sm",
            notice.tone === "error" ? "border-destructive text-destructive" : "border-sky-300",
          )}
        >
          {notice.text}
        </p>
      )}

      {canOperate && (
        <div className="space-y-3">
          {job.status === "PRESENTE" && (
            <Button className={BIG_ACTION} disabled={busy} onClick={start}>
              INICIAR
            </Button>
          )}
          {job.status === "EN_PROCESO" && (
            <Button className={BIG_ACTION} disabled={busy} onClick={finish}>
              FINALIZAR
            </Button>
          )}
          {delayDue && (
            <Button
              variant="destructive"
              className="min-h-14 w-full text-lg font-bold"
              disabled={busy}
              onClick={() => setCancelling(true)}
            >
              Cancelar por demora
            </Button>
          )}
        </div>
      )}

      {/* Antes de cobrar: el premio baja el total. */}
      <JobLoyaltyPanel job={job} hasPending={pending.length > 0} onBusyChange={setLoyaltyBusy} />

      {/* Cobrar vale con saldo en FINALIZADO, RETIRADO con deuda y COBRADO con saldo por un cobro anulado. */}
      {canCharge &&
        !delivering &&
        job.status !== "CANCELADO_DEMORA" &&
        job.balance_due_cents > 0 && (
          <div className="space-y-3">
            {!paying ? (
              <Button
                className={BIG_ACTION}
                disabled={chargeBusy || !methods.data}
                onClick={() => setPaying(true)}
              >
                COBRAR {formatARS(job.balance_due_cents)}
              </Button>
            ) : null}
            {!paying && methods.isError && (
              <div
                role="alert"
                className="space-y-2 rounded-md border border-destructive p-3 text-sm"
              >
                <p>No se pudieron cargar los medios de pago, así que todavía no se puede cobrar.</p>
                <Button variant="outline" onClick={() => void methods.refetch()}>
                  Reintentar
                </Button>
              </div>
            )}
            {paying && (
              <PayPanel
                // El importe se toma al abrir: si cambia el saldo (un premio), arranca de nuevo.
                key={job.balance_due_cents}
                balanceCents={job.balance_due_cents}
                methods={methods.data?.items ?? []}
                busy={chargeBusy}
                onConfirm={(methodId, amount) => void pay(methodId, amount)}
                onCancel={() => setPaying(false)}
              />
            )}
          </div>
        )}

      {/* Cobrar y entregar (D7-2): desde FINALIZADO o COBRADO; con saldo 0 solo deja la propina y entrega. */}
      {canCharge && canDeliver && !paying && !tipping && (
        <div className="space-y-3">
          {!delivering ? (
            <Button
              className={BIG_ACTION}
              disabled={chargeBusy || !methods.data}
              onClick={() => setDelivering(true)}
            >
              COBRAR Y ENTREGAR
            </Button>
          ) : (
            <DeliverPanel
              balanceCents={job.balance_due_cents}
              methods={methods.data?.items ?? []}
              busy={chargeBusy}
              onConfirm={(methodId, tip) => void deliver(methodId, tip)}
              onCancel={() => setDelivering(false)}
            />
          )}
          {!delivering && methodsError && job.balance_due_cents === 0 && (
            <p role="alert" className="text-sm text-destructive">
              No se pudieron cargar los medios de pago.
            </p>
          )}
        </div>
      )}

      {canCharge && finished && !paying && !delivering && (
        <div className="space-y-3">
          {!tipping ? (
            <Button
              variant="outline"
              className={cn(TOUCH_TARGET, "w-full")}
              disabled={busy || !methods.data}
              onClick={() => setTipping(true)}
            >
              Dejar propina
            </Button>
          ) : (
            <TipPanel
              methods={methods.data?.items ?? []}
              busy={busy}
              onConfirm={(tip) => void leaveTip(tip)}
              onCancel={() => setTipping(false)}
            />
          )}
        </div>
      )}

      {canOperate && (job.status === "FINALIZADO" || job.status === "COBRADO") && !delivering && (
        <Button
          variant={job.status === "COBRADO" ? "default" : "outline"}
          className={job.status === "COBRADO" ? BIG_ACTION : "min-h-14 w-full text-lg font-bold"}
          disabled={busy}
          onClick={pickUp}
        >
          RETIRAR
        </Button>
      )}

      <section aria-labelledby="payments-title" className="space-y-2">
        <h2 id="payments-title" className="text-lg font-semibold">
          Cobros
        </h2>
        {job.payments.length === 0 && (
          <p className="text-sm text-muted-foreground">Todavía no hay cobros.</p>
        )}
        <ul className="space-y-2">
          {job.payments.map((p) => (
            <li key={p.id} className="flex items-center justify-between gap-2 text-sm">
              <span className={cn(p.voided && "text-muted-foreground line-through")}>
                {p.kind === "SEÑA" ? "Seña" : p.kind === "DEVOLUCION" ? "Devolución" : "Cobro"}{" "}
                {formatARS(p.amount_cents)} · {formatStamp(p.occurred_at, timeZone)}
              </span>
              {p.voided ? (
                <span className="text-xs text-muted-foreground">Anulado</span>
              ) : voidPending.has(p.id) ? (
                <span className="text-xs font-medium">Anulación pendiente</span>
              ) : (
                canVoid &&
                p.kind === "SALDO" &&
                !p.id.startsWith(PENDING_PREFIX) && (
                  <Button
                    variant="outline"
                    size="sm"
                    disabled={busy}
                    onClick={() => setVoiding(p.id)}
                  >
                    Anular cobro
                  </Button>
                )
              )}
            </li>
          ))}
        </ul>
      </section>

      {tips.length > 0 && (
        <section aria-labelledby="tips-title" className="space-y-2">
          <h2 id="tips-title" className="text-lg font-semibold">
            Propinas
          </h2>
          <p className="text-xs text-muted-foreground">
            Van aparte del servicio: no cuentan para el total ni para el saldo.
          </p>
          <ul className="space-y-2">
            {tips.map((p) => (
              <li key={p.id} className="flex items-center justify-between gap-2 text-sm">
                <span className={cn(p.voided && "text-muted-foreground line-through")}>
                  Propina {formatARS(p.amount_cents)} · {formatStamp(p.occurred_at, timeZone)}
                </span>
                {p.voided ? (
                  <span className="text-xs text-muted-foreground">Anulada</span>
                ) : voidPending.has(p.id) ? (
                  <span className="text-xs font-medium">Anulación pendiente</span>
                ) : p.id.startsWith(PENDING_PREFIX) ? (
                  <span className="text-xs font-medium">Pendiente</span>
                ) : (
                  canVoid && (
                    <Button
                      variant="outline"
                      size="sm"
                      className={TOUCH_TARGET}
                      disabled={busy}
                      onClick={() => setVoiding(p.id)}
                    >
                      Anular propina
                    </Button>
                  )
                )}
              </li>
            ))}
          </ul>
        </section>
      )}

      {canOperate && (job.status === "PRESENTE" || job.status === "EN_PROCESO") && (
        <Link
          href={`/operacion/${id}/recepcion`}
          className={cn(TOUCH_TARGET, "inline-flex items-center text-sm underline")}
        >
          Recepción completa (opcional)
        </Link>
      )}

      <JobTimeline jobId={id} timeZone={timeZone} />

      <ConfirmDialog
        open={cancelling}
        onOpenChange={setCancelling}
        title="Cancelar por demora"
        description="El cliente no llegó a tiempo. Si había seña, se retiene según la política del negocio. Esto no se puede deshacer desde acá."
        confirmLabel="Sí, cancelar por demora"
        variant="destructive"
        onConfirm={async () => {
          const out = await act(KINDS.cancelDelay, "cancelDelay", "cancel-delay", {});
          if (out === null)
            throw new Error("Hay otra acción en curso. Probá de nuevo en un momento.");
          if (out.status === "error")
            throw new Error(operacionErrorMessage(out.error, "cancelDelay"));
        }}
      />
      <ReasonDialog
        open={voiding !== null}
        onOpenChange={(open) => !open && setVoiding(null)}
        title={voidingTip ? "Anular propina" : "Anular cobro"}
        description={
          voidingTip
            ? "La propina queda anulada y sale de la caja y de la bolsa. El saldo del servicio no cambia. Escribí el motivo."
            : "El cobro queda anulado y el saldo vuelve a deber. Escribí el motivo."
        }
        label="Motivo"
        confirmLabel={voidingTip ? "Anular propina" : "Anular cobro"}
        variant="destructive"
        onSubmit={async (reason) => {
          const out = await exec(
            KINDS.void,
            "void",
            { jobId: id, paymentId: voiding ?? undefined, body: { reason } },
            `anular#${voiding}:${id}`,
          );
          // Otra acción en vuelo: el diálogo NO se cierra (no se perdió el motivo escrito).
          if (out === null)
            throw new Error("Hay otra acción en curso. Probá de nuevo en un momento.");
          if (out.status === "error") throw new Error(operacionErrorMessage(out.error, "void"));
        }}
      />
    </section>
  );
}
