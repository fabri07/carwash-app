"use client";

import { useId, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";

import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { NativeSelect } from "@/components/ui/native-select";
import { MODALITIES, StaffPaymentForm } from "./StaffPaymentForm";
import { cajaKeys } from "@/features/caja/queries";
import { costosErrorMessage } from "@/features/gastos/errors";
import { Guard } from "@/features/operacion/Guard";
import { useBusinessTimeZone, usePaymentMethods } from "@/features/operacion/queries";
import { TOUCH_TARGET } from "@/features/operacion/touch";
import { useNow } from "@/features/operacion/useNow";
import { useStableKey } from "@/features/operacion/useStableKey";
import { resumenKeys } from "@/features/resumen/queries";
import { ReasonDialog } from "@/features/turnos/ReasonDialog";
import { formatARS } from "@/lib/money";
import { todayInZone } from "@/lib/period";
import { cn } from "@/lib/utils";
import { empleadosKeys, useEmployees, useStaffPayments } from "./queries";
import { createEmployee, deactivateEmployee, payStaffPayment, voidStaffPayment } from "./service";
import type { StaffPayment, StaffPaymentStatus } from "./types";

const PAGE = 25;

/**
 * `/empleados` (rotulada «Personal»): solo el dueño (Y5). Es el personal que cobra, con o sin cuenta
 * en la app: no es lo mismo que Configuración → Equipo (cuentas con login). El pago nace pendiente y
 * recién al marcarlo pagado sale la plata de la caja, una sola vez.
 */
export function EmpleadosPageClient() {
  return (
    <Guard ownerOnly title="la pantalla de Personal">
      <Personal />
    </Guard>
  );
}

function Personal() {
  const qc = useQueryClient();
  const timeZone = useBusinessTimeZone();
  const today = todayInZone(new Date(useNow(60_000)), timeZone);
  const [showInactive, setShowInactive] = useState(false);
  const employees = useEmployees(showInactive);
  const [status, setStatus] = useState<StaffPaymentStatus | "">("");
  const [offset, setOffset] = useState(0);
  const payments = useStaffPayments(status, { limit: PAGE, offset });
  const methods = usePaymentMethods();
  const [paying, setPaying] = useState<StaffPayment | null>(null);
  const [voiding, setVoiding] = useState<StaffPayment | null>(null);

  const [settled, setSettled] = useState(0);

  const refresh = () =>
    Promise.all([
      qc.invalidateQueries({ queryKey: empleadosKeys.all }),
      qc.invalidateQueries({ queryKey: cajaKeys.all }),
      qc.invalidateQueries({ queryKey: resumenKeys.all }),
    ]);

  return (
    <section aria-labelledby="personal-title" className="space-y-6">
      <div>
        <h1 id="personal-title" className="text-2xl font-semibold">
          Personal
        </h1>
        <p className="text-sm text-muted-foreground">
          Las personas a las que les pagás (con o sin cuenta en la app). Las cuentas con usuario y
          permisos se manejan en Configuración → Equipo.
        </p>
      </div>

      <EmployeeSection
        items={employees.data?.items ?? []}
        loading={employees.isLoading}
        error={employees.isError ? costosErrorMessage(employees.error) : null}
        showInactive={showInactive}
        onShowInactive={setShowInactive}
        onChanged={refresh}
      />

      <StaffPaymentForm
        today={today}
        employees={(employees.data?.items ?? []).filter((e) => e.active)}
        onSaved={refresh}
        settled={settled}
      />

      <div className="space-y-3">
        <div className="flex flex-wrap items-end justify-between gap-3">
          <h2 className="text-lg font-semibold">Pagos al personal</h2>
          <div className="space-y-1">
            <Label htmlFor="p-estado">Estado</Label>
            <NativeSelect
              id="p-estado"
              value={status}
              onChange={(e) => {
                setStatus(e.target.value as StaffPaymentStatus | "");
                setOffset(0);
              }}
            >
              <option value="">Todos</option>
              <option value="PENDIENTE">Pendientes</option>
              <option value="PAGADO">Pagados</option>
            </NativeSelect>
          </div>
        </div>
        {payments.isError && (
          <p role="alert" className="text-sm text-destructive">
            {costosErrorMessage(payments.error)}
          </p>
        )}
        {payments.data && payments.data.items.length === 0 && (
          <p className="text-sm text-muted-foreground">No hay pagos cargados.</p>
        )}
        {payments.data && payments.data.items.length > 0 && (
          <ul className="divide-y rounded-lg border bg-card text-sm">
            {payments.data.items.map((p) => (
              <li key={p.id} className="flex flex-wrap items-center justify-between gap-2 p-3">
                <span className={cn(p.voided && "text-muted-foreground line-through")}>
                  <strong>{p.employee_name}</strong> · {p.period_from.slice(8, 10)}/
                  {p.period_from.slice(5, 7)}–{p.period_to.slice(8, 10)}/{p.period_to.slice(5, 7)} ·{" "}
                  {MODALITIES[p.modality]}
                  {p.is_tip_share ? " · reparto de propinas" : ""}
                </span>
                <span className="flex items-center gap-3">
                  <span className="tabular-nums">{formatARS(p.amount_cents)}</span>
                  <span className="text-xs text-muted-foreground">
                    {p.voided ? "Anulado" : p.status === "PAGADO" ? "Pagado" : "Pendiente"}
                  </span>
                  {!p.voided && p.status === "PENDIENTE" && (
                    <Button size="sm" className={cn(TOUCH_TARGET)} onClick={() => setPaying(p)}>
                      Marcar pagado
                    </Button>
                  )}
                  {!p.voided && (
                    <Button
                      size="sm"
                      variant="outline"
                      className={cn(TOUCH_TARGET)}
                      onClick={() => setVoiding(p)}
                    >
                      Anular
                    </Button>
                  )}
                </span>
              </li>
            ))}
          </ul>
        )}
        {payments.data && payments.data.total > PAGE && (
          <div className="flex items-center justify-between text-sm">
            <Button
              variant="outline"
              className={cn(TOUCH_TARGET)}
              disabled={offset === 0}
              onClick={() => setOffset(Math.max(0, offset - PAGE))}
            >
              Anteriores
            </Button>
            <span>
              {offset + 1}–{Math.min(offset + PAGE, payments.data.total)} de {payments.data.total}
            </span>
            <Button
              variant="outline"
              className={cn(TOUCH_TARGET)}
              disabled={offset + PAGE >= payments.data.total}
              onClick={() => setOffset(offset + PAGE)}
            >
              Siguientes
            </Button>
          </div>
        )}
      </div>

      {paying && (
        <PayDialog
          key={paying.id}
          payment={paying}
          today={today}
          methods={(methods.data?.items ?? [])
            .filter((m) => m.for_expense)
            .map((m) => ({ id: m.id, label: m.label }))}
          onClose={() => setPaying(null)}
          onPaid={() => {
            setSettled((n) => n + 1);
            return refresh();
          }}
        />
      )}
      <ReasonDialog
        open={voiding !== null}
        onOpenChange={(open) => !open && setVoiding(null)}
        title="Anular pago"
        description="Queda anulado, no se borra. Si ya estaba pagado, la plata vuelve a la caja. Escribí el motivo."
        label="Motivo"
        confirmLabel="Anular pago"
        variant="destructive"
        onSubmit={async (reason) => {
          if (!voiding) return;
          try {
            await voidStaffPayment(voiding.id, reason);
          } catch (e) {
            throw new Error(costosErrorMessage(e));
          }
          setSettled((n) => n + 1);
          await refresh();
        }}
      />
    </section>
  );
}

function EmployeeSection({
  items,
  loading,
  error,
  showInactive,
  onShowInactive,
  onChanged,
}: {
  items: { id: string; name: string; active: boolean; notes: string | null }[];
  loading: boolean;
  error: string | null;
  showInactive: boolean;
  onShowInactive: (v: boolean) => void;
  onChanged: () => Promise<unknown>;
}) {
  const nameId = useId();
  const inactiveId = useId();
  const stable = useStableKey("empleado");
  const [name, setName] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);

  async function add(e: React.FormEvent) {
    e.preventDefault();
    if (!name.trim()) return;
    setBusy(true);
    setErr(null);
    try {
      await createEmployee({ name: name.trim() }, stable.key);
      stable.renew();
      setName("");
      await onChanged();
    } catch (x) {
      setErr(costosErrorMessage(x));
    } finally {
      setBusy(false);
    }
  }

  async function deactivate(id: string) {
    setErr(null);
    try {
      await deactivateEmployee(id);
      await onChanged();
    } catch (x) {
      setErr(costosErrorMessage(x));
    }
  }

  return (
    <div className="space-y-3">
      <h2 className="text-lg font-semibold">Personas</h2>
      <form onSubmit={(ev) => void add(ev)} className="flex flex-wrap items-end gap-3">
        <div className="space-y-1">
          <Label htmlFor={nameId}>Nombre</Label>
          <Input
            id={nameId}
            value={name}
            maxLength={80}
            onChange={(e) => setName(e.target.value)}
          />
        </div>
        <Button type="submit" className={cn(TOUCH_TARGET)} disabled={busy || !name.trim()}>
          Agregar
        </Button>
        <div className="flex items-center gap-2">
          <Checkbox
            id={inactiveId}
            checked={showInactive}
            onCheckedChange={(v) => onShowInactive(v === true)}
          />
          <Label htmlFor={inactiveId}>Ver también las que están de baja</Label>
        </div>
      </form>
      {(err ?? error) && (
        <p role="alert" className="text-sm text-destructive">
          {err ?? error}
        </p>
      )}
      {loading && <p className="text-sm text-muted-foreground">Cargando…</p>}
      {!loading && items.length === 0 && (
        <p className="text-sm text-muted-foreground">Todavía no cargaste a nadie.</p>
      )}
      {items.length > 0 && (
        <ul className="divide-y rounded-lg border bg-card text-sm">
          {items.map((p) => (
            <li key={p.id} className="flex flex-wrap items-center justify-between gap-2 p-3">
              <span className={cn(!p.active && "text-muted-foreground")}>
                <strong>{p.name}</strong>
                {p.active ? "" : " · de baja"}
              </span>
              {p.active && (
                <Button
                  size="sm"
                  variant="outline"
                  className={cn(TOUCH_TARGET)}
                  onClick={() => void deactivate(p.id)}
                >
                  Dar de baja
                </Button>
              )}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

function PayDialog({
  payment,
  today,
  methods,
  onClose,
  onPaid,
}: {
  payment: StaffPayment;
  today: string;
  methods: { id: string; label: string }[];
  onClose: () => void;
  onPaid: () => Promise<unknown>;
}) {
  const ids = { method: useId(), date: useId() };
  const stable = useStableKey("pagar");
  const [method, setMethod] = useState("");
  const [date, setDate] = useState(today);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const chosen = method || methods[0]?.id || "";

  async function confirm(e: React.FormEvent) {
    e.preventDefault();
    if (!chosen) return;
    setBusy(true);
    setError(null);
    try {
      await payStaffPayment(payment.id, { payment_method_id: chosen, paid_on: date }, stable.key);
      await onPaid();
      onClose();
    } catch (err) {
      setError(costosErrorMessage(err));
    } finally {
      setBusy(false);
    }
  }

  return (
    <Dialog open onOpenChange={(open) => !open && !busy && onClose()}>
      <DialogContent>
        <form onSubmit={(ev) => void confirm(ev)} className="space-y-4">
          <DialogHeader>
            <DialogTitle>
              Pagar {formatARS(payment.amount_cents)} a {payment.employee_name}
            </DialogTitle>
            <DialogDescription>Al confirmar, sale la plata del medio elegido.</DialogDescription>
          </DialogHeader>
          {methods.length === 0 ? (
            <p role="status" className="text-sm">
              Ningún medio de pago permite egresos: activalo en Configuración → Medios de pago.
            </p>
          ) : (
            <div className="grid gap-3 sm:grid-cols-2">
              <div className="space-y-1">
                <Label htmlFor={ids.method}>Sale de</Label>
                <NativeSelect
                  id={ids.method}
                  value={chosen}
                  onChange={(e) => setMethod(e.target.value)}
                >
                  {methods.map((m) => (
                    <option key={m.id} value={m.id}>
                      {m.label}
                    </option>
                  ))}
                </NativeSelect>
              </div>
              <div className="space-y-1">
                <Label htmlFor={ids.date}>Fecha de pago</Label>
                <Input
                  id={ids.date}
                  type="date"
                  value={date}
                  onChange={(e) => setDate(e.target.value)}
                />
              </div>
            </div>
          )}
          {error && (
            <p role="alert" className="text-sm font-medium text-destructive">
              {error}
            </p>
          )}
          <DialogFooter>
            <Button
              type="button"
              variant="outline"
              className={cn(TOUCH_TARGET)}
              disabled={busy}
              onClick={onClose}
            >
              Volver
            </Button>
            <Button type="submit" className={cn(TOUCH_TARGET)} disabled={busy || !chosen}>
              Confirmar pago
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}
