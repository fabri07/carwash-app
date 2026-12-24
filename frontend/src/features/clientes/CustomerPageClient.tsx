"use client";

import { useState } from "react";
import axios from "axios";
import { ArrowLeft, Car, Pencil, Plus, Star, Unlink, UserRound } from "lucide-react";
import Link from "next/link";
import { useQueryClient } from "@tanstack/react-query";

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
import { EmptyState } from "@/components/ui/empty-state";
import { Guard } from "@/features/operacion/Guard";
import { JOB_STATUS } from "@/features/operacion/status";
import { useSettings } from "@/features/configuracion/queries";
import { CustomerLoyaltySection } from "@/features/fidelidad/CustomerLoyaltySection";
import { useCan } from "@/hooks/usePermission";
import { apiErrorCode, FormSubmitError, genericMessage } from "@/lib/errors";
import { formatARS } from "@/lib/money";
import { BUSINESS_TIME_ZONE } from "@/lib/period";
import { cn } from "@/lib/utils";
import { CustomerForm } from "./CustomerForm";
import { customerError, customerPhone, formatDate, formatPlate, vehicleLabel } from "./format";
import { LinkVehicleDialog } from "./LinkVehicleDialog";
import { Pager } from "./Pager";
import { clientesKeys, useCustomer, useCustomerHistory } from "./queries";
import {
  customerDefaults,
  toNewVehiclePayload,
  toPatchPayload,
  type CustomerInput,
  type NewVehicleInput,
} from "./schemas";
import { addVehicle, linkVehicle, unlinkVehicle, updateCustomer, updateVehicle } from "./service";
import type { CustomerCard, CustomerVehicle, HistoryLine, VehiclePatchPayload } from "./types";
import { NewVehicleForm } from "./NewVehicleForm";
import { VehicleForm } from "./VehicleForm";

const HISTORY_PAGE = 10;

type Dialogs =
  | { kind: "edit" }
  | { kind: "vehicle"; vehicle: CustomerVehicle }
  | { kind: "link" }
  | { kind: "new" }
  | { kind: "unlink"; vehicle: CustomerVehicle }
  | null;

function Stat({ label, value, tone }: { label: string; value: string; tone?: "debt" }) {
  return (
    <div className="rounded-xl border bg-card p-3">
      <dt className="text-xs text-muted-foreground">{label}</dt>
      <dd
        className={cn(
          "mt-1 text-lg font-semibold tabular-nums",
          tone === "debt" && "text-destructive",
        )}
      >
        {value}
      </dd>
    </div>
  );
}

function HistoryRow({ line, timeZone }: { line: HistoryLine; timeZone: string }) {
  const status = JOB_STATUS[line.status];
  return (
    <li className="rounded-xl border bg-card p-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <p className="text-sm font-semibold">{formatDate(line.date, timeZone)}</p>
        <span className={cn("rounded-full border px-2 py-0.5 text-xs font-medium", status.tone)}>
          {status.label}
        </span>
      </div>
      <p className="mt-1 text-sm">
        {line.services.length > 0 ? line.services.join(", ") : "Sin servicios cargados"}
        {line.vehicle_plate && (
          <span className="ml-2 font-mono text-muted-foreground">
            {formatPlate(line.vehicle_plate)}
          </span>
        )}
      </p>
      <dl className="mt-2 flex flex-wrap gap-x-6 gap-y-1 text-sm">
        <div className="flex gap-1">
          <dt className="text-muted-foreground">Total</dt>
          <dd className="tabular-nums">{formatARS(line.total_cents)}</dd>
        </div>
        <div className="flex gap-1">
          <dt className="text-muted-foreground">Pagado</dt>
          <dd className="tabular-nums">{formatARS(line.paid_cents)}</dd>
        </div>
        {line.balance_cents > 0 && (
          <div className="flex gap-1">
            <dt className="text-muted-foreground">Debe</dt>
            <dd className="font-semibold tabular-nums text-destructive">
              {formatARS(line.balance_cents)}
            </dd>
          </div>
        )}
      </dl>
    </li>
  );
}

function History({ id, timeZone }: { id: string; timeZone: string }) {
  const [offset, setOffset] = useState(0);
  const history = useCustomerHistory(id, offset, HISTORY_PAGE);
  const data = history.data;
  return (
    <section aria-labelledby="history-title" className="space-y-3">
      <h2 id="history-title" className="text-lg font-semibold">
        Historial
      </h2>
      {history.isError && !data ? (
        <div role="alert" className="rounded-xl border border-destructive/40 bg-card p-4">
          <p className="text-sm font-medium text-destructive">No pudimos cargar el historial.</p>
          <Button type="button" className="mt-2" onClick={() => void history.refetch()}>
            Reintentar
          </Button>
        </div>
      ) : !data ? (
        <p className="text-sm text-muted-foreground">Cargando historial…</p>
      ) : data.items.length === 0 ? (
        <p className="rounded-xl border bg-card p-4 text-sm text-muted-foreground">
          Todavía no tiene trabajos.
        </p>
      ) : (
        <>
          <ul className="space-y-2" aria-label="Historial de trabajos">
            {data.items.map((line) => (
              <HistoryRow key={line.job_id} line={line} timeZone={timeZone} />
            ))}
          </ul>
          <Pager
            total={data.total}
            limit={data.limit}
            offset={data.offset}
            shown={data.items.length}
            onOffset={setOffset}
          />
        </>
      )}
    </section>
  );
}

function Ficha({ id }: { id: string }) {
  const can = useCan();
  const canEdit = can("CLIENTES_EDITAR");
  const queryClient = useQueryClient();
  const timeZone = useSettings().data?.timezone ?? BUSINESS_TIME_ZONE;
  const customer = useCustomer(id);
  const [dialog, setDialog] = useState<Dialogs>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const close = () => setDialog(null);

  const refresh = () => queryClient.invalidateQueries({ queryKey: clientesKeys.all });

  if (customer.isError && !customer.data) {
    const notFound = axios.isAxiosError(customer.error) && customer.error.response?.status === 404;
    return (
      <section className="rounded-xl border bg-card">
        <EmptyState
          icon={<UserRound className="h-6 w-6" />}
          title={notFound ? "No encontramos a ese cliente" : "No pudimos cargar al cliente"}
          description={
            notFound
              ? "Puede que no exista o que sea de otro negocio."
              : genericMessage(customer.error)
          }
          action={{ label: "Volver a clientes", href: "/clientes" }}
        />
      </section>
    );
  }
  const c: CustomerCard | undefined = customer.data;
  if (!c) return <p className="text-sm text-muted-foreground">Cargando…</p>;

  async function onEdit(values: CustomerInput) {
    const patch = toPatchPayload(values, customerDefaults(c));
    try {
      if (Object.keys(patch).length > 0) await updateCustomer(id, patch);
      await refresh();
      close();
    } catch (e) {
      throw new FormSubmitError(customerError(e));
    }
  }

  async function onVehicle(vehicle: CustomerVehicle, patch: VehiclePatchPayload) {
    try {
      if (Object.keys(patch).length > 0) await updateVehicle(vehicle.id, patch);
      await refresh();
      close();
    } catch (e) {
      throw new FormSubmitError(customerError(e));
    }
  }

  async function onNewVehicle(values: NewVehicleInput) {
    try {
      await addVehicle(
        id,
        toNewVehiclePayload(values, (customer.data?.vehicles.length ?? 0) === 0),
      );
      await refresh();
      close();
    } catch (e) {
      if (apiErrorCode(e) === "PLATE_TAKEN") {
        throw new FormSubmitError({
          field: "plate",
          message:
            "Esa patente ya está cargada. Cerrá esta ventana y usá «Vincular auto» para buscarla.",
        });
      }
      throw new FormSubmitError(customerError(e));
    }
  }

  async function onLink(vehicleId: string, isPrimary: boolean) {
    try {
      await linkVehicle(id, vehicleId, isPrimary);
      await refresh();
      close();
    } catch (e) {
      throw new Error(customerError(e).message);
    }
  }

  async function makePrimary(v: CustomerVehicle) {
    setNotice(null);
    try {
      await linkVehicle(id, v.id, true);
      await refresh();
    } catch (e) {
      setNotice(customerError(e).message);
    }
  }

  async function onUnlink(v: CustomerVehicle) {
    try {
      await unlinkVehicle(id, v.id);
      await refresh();
    } catch (e) {
      throw new Error(customerError(e).message);
    }
  }

  const stats = c.stats;
  const phone = customerPhone(c);
  const editing = dialog?.kind === "edit";

  return (
    <section aria-labelledby="customer-title" className="space-y-5">
      <Link
        href="/clientes"
        className="inline-flex min-h-touch items-center gap-1 text-sm text-muted-foreground hover:text-foreground"
      >
        <ArrowLeft className="h-4 w-4" aria-hidden="true" />
        Volver a clientes
      </Link>

      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0">
          <h1 id="customer-title" className="text-2xl font-semibold">
            {c.name}
          </h1>
          <p className="text-sm text-muted-foreground">{phone || "Sin teléfono"}</p>
          {c.email && <p className="text-sm text-muted-foreground">{c.email}</p>}
          {c.notes && <p className="mt-2 max-w-prose whitespace-pre-line text-sm">{c.notes}</p>}
        </div>
        {canEdit && (
          <Button type="button" variant="outline" onClick={() => setDialog({ kind: "edit" })}>
            <Pencil aria-hidden="true" />
            Editar
          </Button>
        )}
      </div>

      {stats.debt_cents > 0 && (
        <div
          role="status"
          className="rounded-xl border border-destructive/40 bg-destructive/5 p-3 text-sm"
        >
          <span className="font-semibold text-destructive">Debe {formatARS(stats.debt_cents)}</span>{" "}
          en trabajos ya terminados. El detalle está en el historial.
        </div>
      )}

      <dl className="grid grid-cols-2 gap-2 md:grid-cols-4" aria-label="Estadísticas">
        <Stat label="Lavados cobrados" value={String(stats.washes)} />
        <Stat label="Facturado" value={formatARS(stats.invoiced_cents)} />
        <Stat
          label="Deuda"
          value={formatARS(stats.debt_cents)}
          tone={stats.debt_cents > 0 ? "debt" : undefined}
        />
        <Stat
          label="Último lavado"
          value={stats.last_visit_at ? formatDate(stats.last_visit_at, timeZone) : "Sin lavados"}
        />
      </dl>

      <CustomerLoyaltySection customerId={id} />

      <section aria-labelledby="vehicles-title" className="space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h2 id="vehicles-title" className="text-lg font-semibold">
            Autos
          </h2>
          {canEdit && (
            <div className="flex flex-wrap gap-2">
              <Button type="button" variant="outline" onClick={() => setDialog({ kind: "link" })}>
                <Plus aria-hidden="true" />
                Vincular auto
              </Button>
              <Button type="button" onClick={() => setDialog({ kind: "new" })}>
                <Car aria-hidden="true" />
                Agregar auto nuevo
              </Button>
            </div>
          )}
        </div>
        {notice && (
          <p role="alert" className="text-sm font-medium text-destructive">
            {notice}
          </p>
        )}
        {c.vehicles.length === 0 ? (
          <p className="rounded-xl border bg-card p-4 text-sm text-muted-foreground">
            No tiene autos vinculados.
          </p>
        ) : (
          <ul className="space-y-2" aria-label="Autos del cliente">
            {c.vehicles.map((v) => (
              <li
                key={v.id}
                className="flex flex-wrap items-center justify-between gap-3 rounded-xl border bg-card p-3"
              >
                <div className="flex min-w-0 items-center gap-3">
                  <Car className="h-5 w-5 shrink-0 text-muted-foreground" aria-hidden="true" />
                  <div className="min-w-0">
                    <p className="flex flex-wrap items-center gap-2">
                      <span className="font-mono text-base font-semibold">
                        {formatPlate(v.plate)}
                      </span>
                      {v.is_primary && <Badge>Principal</Badge>}
                    </p>
                    <p className="text-sm text-muted-foreground">
                      {vehicleLabel(v) || "Sin marca ni modelo cargados"}
                    </p>
                  </div>
                </div>
                {canEdit && (
                  <div className="flex flex-wrap gap-2">
                    {!v.is_primary && (
                      <Button
                        type="button"
                        variant="outline"
                        size="sm"
                        onClick={() => void makePrimary(v)}
                        aria-label={`Marcar ${formatPlate(v.plate)} como principal`}
                      >
                        <Star aria-hidden="true" />
                        Principal
                      </Button>
                    )}
                    <Button
                      type="button"
                      variant="outline"
                      size="sm"
                      onClick={() => setDialog({ kind: "vehicle", vehicle: v })}
                      aria-label={`Corregir ${formatPlate(v.plate)}`}
                    >
                      <Pencil aria-hidden="true" />
                      Corregir
                    </Button>
                    <Button
                      type="button"
                      variant="outline"
                      size="sm"
                      onClick={() => setDialog({ kind: "unlink", vehicle: v })}
                      aria-label={`Desvincular ${formatPlate(v.plate)}`}
                    >
                      <Unlink aria-hidden="true" />
                      Desvincular
                    </Button>
                  </div>
                )}
              </li>
            ))}
          </ul>
        )}
      </section>

      <History id={id} timeZone={timeZone} />

      <Dialog open={editing} onOpenChange={(open) => !open && close()}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>Editar cliente</DialogTitle>
            <DialogDescription>
              Si el teléfono ya es de otro cliente no se pueden fusionar: corregí uno de los dos.
            </DialogDescription>
          </DialogHeader>
          {editing && <CustomerForm customer={c} onSubmit={onEdit} onCancel={close} />}
        </DialogContent>
      </Dialog>

      <Dialog open={dialog?.kind === "vehicle"} onOpenChange={(open) => !open && close()}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>Corregir auto</DialogTitle>
            <DialogDescription>
              Cambiar la patente corrige el mismo auto: su historial se conserva.
            </DialogDescription>
          </DialogHeader>
          {dialog?.kind === "vehicle" && (
            <VehicleForm
              vehicle={dialog.vehicle}
              onSubmit={(patch) => onVehicle(dialog.vehicle, patch)}
              onCancel={close}
            />
          )}
        </DialogContent>
      </Dialog>

      <Dialog open={dialog?.kind === "new"} onOpenChange={(open) => !open && close()}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>Agregar auto nuevo</DialogTitle>
            <DialogDescription>
              Crea el auto y lo deja vinculado a {c.name}. Para uno que ya existe, usá «Vincular
              auto».
            </DialogDescription>
          </DialogHeader>
          {dialog?.kind === "new" && <NewVehicleForm onSubmit={onNewVehicle} onCancel={close} />}
        </DialogContent>
      </Dialog>

      {dialog?.kind === "link" && (
        <LinkVehicleDialog
          open
          onOpenChange={(open) => !open && close()}
          customer={c}
          onLink={onLink}
        />
      )}

      {dialog?.kind === "unlink" && (
        <ConfirmDialog
          open
          onOpenChange={(open) => !open && close()}
          title="Desvincular auto"
          description={`${formatPlate(dialog.vehicle.plate)} deja de figurar entre los autos de ${c.name}. El auto y su historial no se borran.`}
          confirmLabel="Desvincular"
          variant="destructive"
          onConfirm={async () => {
            await onUnlink(dialog.vehicle);
            close();
          }}
        />
      )}
    </section>
  );
}

/** `/clientes/[id]` (FASE-7-CONTRATO §6): la ficha con autos, estadísticas, deuda e historial. */
export function CustomerPageClient({ id }: { id: string }) {
  return (
    <Guard permission="CLIENTES_VER" title="clientes">
      <Ficha id={id} />
    </Guard>
  );
}
