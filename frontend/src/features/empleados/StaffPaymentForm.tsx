"use client";

import { useEffect, useState } from "react";
import { useForm } from "react-hook-form";
import { zodResolver } from "@hookform/resolvers/zod";

import { Button } from "@/components/ui/button";
import { Form } from "@/components/ui/form";
import { MoneyField, SelectField, SwitchField, TextField } from "@/features/configuracion/fields";
import { costosErrorMessage } from "@/features/gastos/errors";
import { staffPaymentSchema, type StaffPaymentInput } from "@/features/gastos/schemas";
import { TOUCH_TARGET } from "@/features/operacion/touch";
import { useStableKey } from "@/features/operacion/useStableKey";
import { useFormSubmit } from "@/hooks/useFormSubmit";
import { cn } from "@/lib/utils";
import { createStaffPayment } from "./service";

export const MODALITIES = {
  POR_HORA: "Por hora",
  POR_DIA: "Por día",
  PORCENTAJE_POR_VEHICULO: "Porcentaje por vehículo",
} as const;

/**
 * Pago al personal: nace PENDIENTE, no mueve caja ni resultado hasta marcarlo pagado. La modalidad es
 * informativa (el importe se carga a mano, D7B-7). Un reparto de propinas no puede pasar del neto de
 * la bolsa del período (R8): lo valida el servidor.
 */
export function StaffPaymentForm({
  today,
  employees,
  onSaved,
  settled,
}: {
  today: string;
  employees: { id: string; name: string }[];
  onSaved: () => Promise<unknown>;
  /** Cambia cuando un pago se marca pagado o se anula: el aviso de «pendiente» ya no vale. */
  settled: number;
}) {
  const stable = useStableKey("pago-personal");
  const [notice, setNotice] = useState<string | null>(null);
  const form = useForm<StaffPaymentInput>({
    resolver: zodResolver(staffPaymentSchema),
    defaultValues: {
      employee_id: "",
      amount: null,
      period_from: today,
      period_to: today,
      modality: "POR_DIA",
      is_tip_share: false,
    },
  });
  useEffect(() => setNotice(null), [settled]);
  const { onSubmit, formError } = useFormSubmit(form, async (v) => {
    setNotice(null);
    try {
      await createStaffPayment(
        {
          employee_id: v.employee_id,
          amount_cents: v.amount as number,
          period_from: v.period_from,
          period_to: v.period_to,
          modality: v.modality,
          is_tip_share: v.is_tip_share,
        },
        stable.key,
      );
    } catch (e) {
      throw new Error(costosErrorMessage(e));
    }
    stable.renew();
    form.reset({ ...form.getValues(), amount: null, is_tip_share: false });
    setNotice("Pago cargado como pendiente: todavía no sale plata de la caja.");
    await onSaved();
  });

  // El valor por defecto es el primero de la lista y se fija cuando ésta llega (no en pleno render);
  // también si dan de baja a la persona elegida.
  useEffect(() => {
    const first = employees[0]?.id;
    const chosen = form.getValues("employee_id");
    if (first && !employees.some((e) => e.id === chosen)) form.setValue("employee_id", first);
  }, [employees, form]);

  if (employees.length === 0) {
    return (
      <div className="rounded-xl border bg-card p-4">
        <h2 className="text-lg font-semibold">Cargar un pago al personal</h2>
        <p className="text-sm text-muted-foreground">Primero agregá a una persona.</p>
      </div>
    );
  }

  return (
    <Form {...form}>
      <form
        onSubmit={onSubmit}
        noValidate
        className="space-y-3 rounded-xl border bg-card p-4"
        aria-label="Cargar un pago al personal"
      >
        <h2 className="text-lg font-semibold">Cargar un pago al personal</h2>
        <div className="grid gap-3 sm:grid-cols-2">
          <SelectField
            control={form.control}
            name="employee_id"
            label="Persona"
            options={employees.map((e) => ({ value: e.id, label: e.name }))}
          />
          <MoneyField control={form.control} name="amount" label="Importe" />
          <TextField control={form.control} name="period_from" label="Período desde" type="date" />
          <TextField control={form.control} name="period_to" label="Período hasta" type="date" />
          <SelectField
            control={form.control}
            name="modality"
            label="Cómo se calculó (informativo)"
            options={Object.entries(MODALITIES).map(([value, label]) => ({ value, label }))}
          />
          <SwitchField control={form.control} name="is_tip_share" label="Es reparto de propinas" />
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
          Cargar pago
        </Button>
      </form>
    </Form>
  );
}
