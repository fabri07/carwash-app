"use client";

import { useId, useState } from "react";

import { Button } from "@/components/ui/button";
import { Label } from "@/components/ui/label";
import { MoneyInput } from "@/components/ui/money-input";
import { NativeSelect } from "@/components/ui/native-select";
import { formatARS } from "@/lib/money";
import { defaultPaymentMethod } from "./queries";
import { BIG_ACTION, TOUCH_TARGET } from "./touch";
import { cn } from "@/lib/utils";
import type { PaymentMethod } from "@/types/api";

/**
 * Segundo toque de COBRAR (el primero lo abre): el medio de pago ya viene elegido (el efectivo, o el
 * primero que cobre, §12.8) y el importe es el saldo. CONFIRMAR registra el cobro con la hora de
 * ESTE toque. El importe y el medio se pueden cambiar antes (cobro parcial, otro medio), sin que el
 * camino normal los pida.
 */
export function PayPanel({
  balanceCents,
  methods,
  busy,
  onConfirm,
  onCancel,
}: {
  balanceCents: number;
  methods: PaymentMethod[];
  busy: boolean;
  /** `amountCents` es `undefined` cuando se cobra el saldo completo (el servidor lo calcula). */
  onConfirm: (methodId: string, amountCents: number | undefined) => void;
  onCancel: () => void;
}) {
  const ids = { method: useId(), amount: useId() };
  const incomes = methods.filter((m) => m.for_income);
  const [methodId, setMethodId] = useState(() => defaultPaymentMethod(methods)?.id ?? "");
  const [amount, setAmount] = useState<number | null>(balanceCents);

  if (incomes.length === 0) {
    return (
      <p role="alert" className="rounded-md border p-3 text-sm text-destructive">
        No hay un medio de pago que acepte cobros. Cargalo en Negocio.
      </p>
    );
  }
  const valid = amount !== null && amount > 0 && amount <= balanceCents;

  return (
    <div className="space-y-3 rounded-lg border-2 border-primary p-4">
      <div className="grid gap-3 sm:grid-cols-2">
        <div className="space-y-1">
          <Label htmlFor={ids.method}>Medio de pago</Label>
          <NativeSelect
            id={ids.method}
            value={methodId}
            onChange={(e) => setMethodId(e.target.value)}
          >
            {incomes.map((m) => (
              <option key={m.id} value={m.id}>
                {m.label}
              </option>
            ))}
          </NativeSelect>
        </div>
        <div className="space-y-1">
          <Label htmlFor={ids.amount}>Importe</Label>
          <MoneyInput id={ids.amount} value={amount} onChange={setAmount} />
        </div>
      </div>
      {!valid && (
        <p role="alert" className="text-sm text-destructive">
          El importe tiene que ser mayor a cero y no superar el saldo ({formatARS(balanceCents)}).
        </p>
      )}
      <Button
        className={cn(BIG_ACTION)}
        disabled={busy || !valid || !methodId}
        onClick={() =>
          onConfirm(methodId, amount === balanceCents ? undefined : (amount ?? undefined))
        }
      >
        CONFIRMAR COBRO {valid ? formatARS(amount) : ""}
      </Button>
      <Button variant="outline" className="w-full" disabled={busy} onClick={onCancel}>
        Volver
      </Button>
    </div>
  );
}

/** Propina a mandar: su importe y SU medio (puede no ser el del servicio, M5). */
export interface TipChoice {
  methodId: string;
  amountCents: number;
}

/**
 * Campos de la propina, compartidos por "Cobrar y entregar" y por "Dejar propina". Va aparte del
 * saldo: nunca se suma ni se muestra como parte de lo que debe el servicio (M4). `required` = no hay
 * "sin propina" (es el panel de dejar una propina); si no, arranca apagada y se enciende a pedido.
 */
function TipFields({
  methods,
  required,
  onChange,
}: {
  methods: PaymentMethod[];
  required: boolean;
  /** `undefined` = sin propina; `null` = encendida pero todavía inválida. */
  onChange: (tip: TipChoice | null | undefined) => void;
}) {
  const ids = { method: useId(), amount: useId() };
  const incomes = methods.filter((m) => m.for_income);
  const [on, setOn] = useState(required);
  const [methodId, setMethodId] = useState(() => defaultPaymentMethod(methods)?.id ?? "");
  const [amount, setAmount] = useState<number | null>(null);

  function emit(next: { on: boolean; methodId: string; amount: number | null }) {
    if (!next.on) return onChange(undefined);
    const ok = next.amount !== null && next.amount > 0 && next.methodId !== "";
    onChange(ok ? { methodId: next.methodId, amountCents: next.amount as number } : null);
  }
  return (
    <div className="space-y-3 rounded-md border border-dashed p-3">
      {!required && (
        <Button
          type="button"
          variant={on ? "default" : "outline"}
          className={cn(TOUCH_TARGET, "w-full")}
          aria-pressed={on}
          onClick={() => {
            setOn(!on);
            emit({ on: !on, methodId, amount });
          }}
        >
          {on ? "Quitar la propina" : "Agregar propina"}
        </Button>
      )}
      {on && (
        <div className="grid gap-3 sm:grid-cols-2">
          <div className="space-y-1">
            <Label htmlFor={ids.method}>Medio de la propina</Label>
            <NativeSelect
              id={ids.method}
              value={methodId}
              onChange={(e) => {
                setMethodId(e.target.value);
                emit({ on, methodId: e.target.value, amount });
              }}
            >
              {incomes.map((m) => (
                <option key={m.id} value={m.id}>
                  {m.label}
                </option>
              ))}
            </NativeSelect>
          </div>
          <div className="space-y-1">
            <Label htmlFor={ids.amount}>Importe de la propina</Label>
            <MoneyInput
              id={ids.amount}
              value={amount}
              onChange={(v) => {
                setAmount(v);
                emit({ on, methodId, amount: v });
              }}
            />
          </div>
          <p className="text-xs text-muted-foreground sm:col-span-2">
            La propina va aparte: no se suma al saldo del servicio y entra a la caja de su medio.
          </p>
        </div>
      )}
    </div>
  );
}

/**
 * "Cobrar y entregar" (D7-2): cobra el saldo completo (el servidor lo calcula: R-N6 no permite otro
 * importe), la propina opcional y retira, en 2 toques. Vale con saldo 0 (la seña cubrió todo): ahí
 * solo deja la propina y entrega. El medio es el del saldo; con saldo 0 no se muestra.
 */
export function DeliverPanel({
  balanceCents,
  methods,
  busy,
  onConfirm,
  onCancel,
}: {
  balanceCents: number;
  methods: PaymentMethod[];
  busy: boolean;
  onConfirm: (methodId: string, tip: TipChoice | undefined) => void;
  onCancel: () => void;
}) {
  const methodId_ = useId();
  const incomes = methods.filter((m) => m.for_income);
  const [methodId, setMethodId] = useState(() => defaultPaymentMethod(methods)?.id ?? "");
  const [tip, setTip] = useState<TipChoice | null | undefined>(undefined);

  if (incomes.length === 0) {
    return (
      <p role="alert" className="rounded-md border p-3 text-sm text-destructive">
        No hay un medio de pago que acepte cobros. Cargalo en Negocio.
      </p>
    );
  }
  const valid = tip !== null && methodId !== "";

  return (
    <div className="space-y-3 rounded-lg border-2 border-primary p-4">
      <p className="text-sm font-medium">
        {balanceCents > 0
          ? `Se cobra el saldo completo (${formatARS(balanceCents)}) y se entrega el auto.`
          : "El servicio ya está pagado: se entrega el auto."}
      </p>
      {balanceCents > 0 && (
        <div className="space-y-1">
          <Label htmlFor={methodId_}>Medio de pago</Label>
          <NativeSelect
            id={methodId_}
            value={methodId}
            onChange={(e) => setMethodId(e.target.value)}
          >
            {incomes.map((m) => (
              <option key={m.id} value={m.id}>
                {m.label}
              </option>
            ))}
          </NativeSelect>
        </div>
      )}
      <TipFields methods={methods} required={false} onChange={setTip} />
      {tip === null && (
        <p role="status" className="text-sm text-muted-foreground">
          Escribí el importe de la propina (mayor a cero) o quitala.
        </p>
      )}
      <Button
        className={cn(BIG_ACTION)}
        disabled={busy || !valid}
        onClick={() => onConfirm(methodId, tip ?? undefined)}
      >
        CONFIRMAR COBRAR Y ENTREGAR
      </Button>
      <Button
        variant="outline"
        className={cn(TOUCH_TARGET, "w-full")}
        disabled={busy}
        onClick={onCancel}
      >
        Volver
      </Button>
    </div>
  );
}

/** "Dejar propina" después de cobrar (o de entregar): `POST /jobs/{id}/tips`. */
export function TipPanel({
  methods,
  busy,
  onConfirm,
  onCancel,
}: {
  methods: PaymentMethod[];
  busy: boolean;
  onConfirm: (tip: TipChoice) => void;
  onCancel: () => void;
}) {
  const [tip, setTip] = useState<TipChoice | null | undefined>(null);
  if (methods.filter((m) => m.for_income).length === 0) {
    return (
      <p role="alert" className="rounded-md border p-3 text-sm text-destructive">
        No hay un medio de pago que acepte cobros. Cargalo en Negocio.
      </p>
    );
  }
  return (
    <div className="space-y-3 rounded-lg border-2 border-primary p-4">
      <TipFields methods={methods} required onChange={setTip} />
      <Button
        className={cn(BIG_ACTION)}
        disabled={busy || !tip}
        onClick={() => tip && onConfirm(tip)}
      >
        CONFIRMAR PROPINA {tip ? formatARS(tip.amountCents) : ""}
      </Button>
      <Button
        variant="outline"
        className={cn(TOUCH_TARGET, "w-full")}
        disabled={busy}
        onClick={onCancel}
      >
        Volver
      </Button>
    </div>
  );
}
