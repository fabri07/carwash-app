"use client";

import { useEffect, useState } from "react";
import { useForm } from "react-hook-form";
import { zodResolver } from "@hookform/resolvers/zod";
import { useQueryClient } from "@tanstack/react-query";

import { Button } from "@/components/ui/button";
import { Form } from "@/components/ui/form";
import { cajaKeys } from "@/features/caja/queries";
import { MoneyField, SelectField, TextField } from "@/features/configuracion/fields";
import { TOUCH_TARGET } from "@/features/operacion/touch";
import { useStableKey } from "@/features/operacion/useStableKey";
import { resumenKeys } from "@/features/resumen/queries";
import { useFormSubmit } from "@/hooks/useFormSubmit";
import { cn } from "@/lib/utils";
import { costosErrorMessage } from "./errors";
import type { MethodOption } from "./ExpenseForm";
import { gastosKeys } from "./queries";
import { withdrawalSchema, type WithdrawalInput } from "./schemas";
import { createWithdrawal } from "./service";

/**
 * Retiro del dueño (D7B-1): sale plata de un medio pero NO es un gasto, no baja el resultado
 * operativo (R1), solo el dinero disponible. Se carga con señal (no va por la cola, D7B-9).
 */
export function WithdrawalForm({ today, methods }: { today: string; methods: MethodOption[] }) {
  const qc = useQueryClient();
  const apt = methods.filter((m) => m.forExpense);
  const stable = useStableKey("retiro");
  const [notice, setNotice] = useState<string | null>(null);
  const form = useForm<WithdrawalInput>({
    resolver: zodResolver(withdrawalSchema),
    defaultValues: { withdrawal_date: today, concept: "", amount: null, payment_method_id: "" },
  });
  const { onSubmit, formError } = useFormSubmit(form, async (v) => {
    setNotice(null);
    try {
      await createWithdrawal(
        {
          withdrawal_date: v.withdrawal_date,
          concept: v.concept,
          amount_cents: v.amount as number,
          payment_method_id: v.payment_method_id,
        },
        stable.key,
      );
    } catch (e) {
      throw new Error(costosErrorMessage(e));
    }
    stable.renew();
    form.reset({ ...form.getValues(), concept: "", amount: null });
    setNotice("Retiro guardado.");
    await Promise.all([
      qc.invalidateQueries({ queryKey: gastosKeys.all }),
      qc.invalidateQueries({ queryKey: cajaKeys.all }),
      qc.invalidateQueries({ queryKey: resumenKeys.all }),
    ]);
  });

  // El valor por defecto es el primero de la lista y se fija cuando ésta llega (no en pleno render).
  const first = apt[0]?.id ?? "";
  useEffect(() => {
    if (first && !form.getValues("payment_method_id")) form.setValue("payment_method_id", first);
  }, [first, form]);

  if (methods.length > 0 && apt.length === 0) {
    return (
      <p role="status" className="rounded-md border border-amber-300 bg-amber-50 p-3 text-sm">
        Ningún medio de pago permite egresos: activalo en Configuración → Medios de pago.
      </p>
    );
  }

  return (
    <Form {...form}>
      <form
        onSubmit={onSubmit}
        noValidate
        className="space-y-3 rounded-xl border bg-card p-4"
        aria-label="Registrar un retiro"
      >
        <h2 className="text-lg font-semibold">Registrar un retiro del dueño</h2>
        <p className="text-sm text-muted-foreground">
          Un retiro no es un gasto: no cambia el resultado operativo, solo baja el dinero
          disponible.
        </p>
        <div className="grid gap-3 sm:grid-cols-2">
          <TextField control={form.control} name="withdrawal_date" label="Fecha" type="date" />
          <MoneyField control={form.control} name="amount" label="Importe" />
          <TextField control={form.control} name="concept" label="Concepto" />
          <SelectField
            control={form.control}
            name="payment_method_id"
            label="Sale de"
            options={apt.map((m) => ({ value: m.id, label: m.label }))}
          />
        </div>
        {formError && (
          <p role="alert" className="text-sm font-medium text-destructive">
            {formError}
          </p>
        )}
        {notice && (
          <p role="status" className="text-sm text-muted-foreground">
            {notice}
          </p>
        )}
        <Button type="submit" className={cn(TOUCH_TARGET)} disabled={form.formState.isSubmitting}>
          Guardar retiro
        </Button>
      </form>
    </Form>
  );
}
