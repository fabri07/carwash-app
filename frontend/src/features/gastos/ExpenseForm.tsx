"use client";

import { useEffect, useState } from "react";
import Link from "next/link";
import { useForm } from "react-hook-form";
import { zodResolver } from "@hookform/resolvers/zod";

import { Button } from "@/components/ui/button";
import { Form } from "@/components/ui/form";
import { MoneyField, SelectField, TextField } from "@/features/configuracion/fields";
import { TOUCH_TARGET } from "@/features/operacion/touch";
import { useStableKey } from "@/features/operacion/useStableKey";
import { useFormSubmit } from "@/hooks/useFormSubmit";
import { cn } from "@/lib/utils";
import { costosErrorMessage } from "./errors";
import { useExpenseCategories } from "./queries";
import { expenseSchema, type ExpenseInput } from "./schemas";
import { useExpenseSend, useQueuedExpenses } from "./useGastosOffline";

const QUEUED_NOTICE = "Sin señal: el gasto quedó guardado en el celular y se envía solo al volver.";

export interface MethodOption {
  id: string;
  label: string;
  forExpense: boolean;
}

/**
 * Alta de un gasto. La categoría es texto libre con sugerencias de las ya usadas (D7B-2). Sale por la
 * cola offline: sin señal queda encolado y se envía al volver, una sola vez. Sin ningún medio de
 * pago habilitado para egresos no hay con qué cargar: se explica qué activar y se enlaza a esa pantalla.
 */
export function ExpenseForm({ today, methods }: { today: string; methods: MethodOption[] }) {
  const send = useExpenseSend();
  const categories = useExpenseCategories();
  const apt = methods.filter((m) => m.forExpense);
  const stable = useStableKey("gasto");
  const [notice, setNotice] = useState<string | null>(null);
  // El aviso de «sin señal» vale solo mientras quede algo por enviar.
  const waiting = useQueuedExpenses().pending.length > 0;
  const form = useForm<ExpenseInput>({
    resolver: zodResolver(expenseSchema),
    defaultValues: {
      expense_date: today,
      category: "",
      description: "",
      amount: null,
      payment_method_id: "",
    },
  });
  const { onSubmit, formError } = useFormSubmit(form, async (v) => {
    setNotice(null);
    const outcome = await send(
      {
        expense_date: v.expense_date,
        category: v.category,
        ...(v.description ? { description: v.description } : {}),
        amount_cents: v.amount as number,
        payment_method_id: v.payment_method_id,
      },
      stable.key,
    );
    if (outcome.status === "error") throw new Error(costosErrorMessage(outcome.error));
    setNotice(outcome.status === "queued" ? QUEUED_NOTICE : "Gasto guardado.");
    stable.renew();
    form.reset({ ...form.getValues(), category: "", description: "", amount: null });
  });

  // El valor por defecto es el primero de la lista y se fija cuando ésta llega (no en pleno render).
  const first = apt[0]?.id ?? "";
  useEffect(() => {
    if (first && !form.getValues("payment_method_id")) form.setValue("payment_method_id", first);
  }, [first, form]);

  if (methods.length > 0 && apt.length === 0) {
    return (
      <p role="status" className="rounded-md border border-amber-300 bg-amber-50 p-3 text-sm">
        Ningún medio de pago está habilitado para egresos. Activá «Sirve para pagar gastos» en{" "}
        <Link href="/configuracion" className="font-medium underline">
          Configuración → Medios de pago
        </Link>{" "}
        para poder cargar gastos.
      </p>
    );
  }

  return (
    <Form {...form}>
      <form
        onSubmit={onSubmit}
        noValidate
        className="space-y-3 rounded-xl border bg-card p-4"
        aria-label="Cargar un gasto"
      >
        <h2 className="text-lg font-semibold">Cargar un gasto</h2>
        <div className="grid gap-3 sm:grid-cols-2">
          <TextField control={form.control} name="expense_date" label="Fecha" type="date" />
          <MoneyField control={form.control} name="amount" label="Importe" />
          <TextField control={form.control} name="category" label="Categoría" />
          <SelectField
            control={form.control}
            name="payment_method_id"
            label="Sale de"
            options={apt.map((m) => ({ value: m.id, label: m.label }))}
          />
        </div>
        {(categories.data?.items.length ?? 0) > 0 && (
          <div className="flex flex-wrap gap-2" role="group" aria-label="Categorías ya usadas">
            {categories.data?.items.slice(0, 8).map((c) => (
              <Button
                key={c.category}
                type="button"
                size="sm"
                variant="outline"
                onClick={() => form.setValue("category", c.category, { shouldValidate: true })}
              >
                {c.category}
              </Button>
            ))}
          </div>
        )}
        <TextField control={form.control} name="description" label="Detalle (opcional)" />
        {formError && (
          <p role="alert" className="text-sm font-medium text-destructive">
            {formError}
          </p>
        )}
        {notice && (notice !== QUEUED_NOTICE || waiting) && (
          <p role="status" className="text-sm text-muted-foreground">
            {notice}
          </p>
        )}
        <Button type="submit" className={cn(TOUCH_TARGET)} disabled={form.formState.isSubmitting}>
          Guardar gasto
        </Button>
      </form>
    </Form>
  );
}
