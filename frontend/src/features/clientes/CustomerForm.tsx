"use client";

import { useForm } from "react-hook-form";
import { zodResolver } from "@hookform/resolvers/zod";

import { Form } from "@/components/ui/form";
import { DialogFormFooter, TextField } from "@/features/configuracion/fields";
import { useFormSubmit } from "@/hooks/useFormSubmit";
import { customerDefaults, customerSchema, type CustomerInput } from "./schemas";
import type { CustomerCard } from "./types";

interface CustomerFormProps {
  /** Sin cliente, es un alta. */
  customer?: CustomerCard;
  onSubmit: (values: CustomerInput) => Promise<void>;
  onCancel: () => void;
}

/** Alta y edición de un cliente. El teléfono se tipea como se quiera: lo normaliza el backend. */
export function CustomerForm({ customer, onSubmit, onCancel }: CustomerFormProps) {
  const form = useForm<CustomerInput>({
    resolver: zodResolver(customerSchema),
    defaultValues: customerDefaults(customer),
  });
  const { onSubmit: submit, formError } = useFormSubmit(form, onSubmit);
  return (
    <Form {...form}>
      <form onSubmit={submit} noValidate className="space-y-4">
        <TextField control={form.control} name="name" label="Nombre" autoComplete="off" />
        <TextField
          control={form.control}
          name="phone"
          label="Teléfono"
          type="tel"
          inputMode="tel"
          placeholder="351 555-1234"
          hint="Con código de área, sin 0 ni 15. Si le ponés +54 9 también sirve."
        />
        <TextField
          control={form.control}
          name="email"
          label="Email (opcional)"
          type="email"
          inputMode="text"
        />
        <TextField control={form.control} name="notes" label="Notas (opcional)" multiline />
        <DialogFormFooter
          formError={formError}
          submitting={form.formState.isSubmitting}
          submitLabel={customer ? "Guardar cambios" : "Crear cliente"}
          onCancel={onCancel}
        />
      </form>
    </Form>
  );
}
