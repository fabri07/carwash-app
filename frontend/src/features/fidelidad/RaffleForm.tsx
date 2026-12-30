"use client";

import { useForm } from "react-hook-form";
import { zodResolver } from "@hookform/resolvers/zod";

import { Form } from "@/components/ui/form";
import { DialogFormFooter, TextField } from "@/features/configuracion/fields";
import { useFormSubmit } from "@/hooks/useFormSubmit";
import { RewardFields } from "./RewardFields";
import { raffleDefaults, raffleSchema, type RaffleInput } from "./schemas";

/** Un sorteo nuevo. No se edita después: si está mal, se elimina y se crea otro. */
export function RaffleForm({
  onSubmit,
  onCancel,
}: {
  onSubmit: (values: RaffleInput) => Promise<void>;
  onCancel: () => void;
}) {
  const form = useForm<RaffleInput>({
    resolver: zodResolver(raffleSchema),
    defaultValues: raffleDefaults,
  });
  const { onSubmit: submit, formError } = useFormSubmit(form, onSubmit);
  return (
    <Form {...form}>
      <form onSubmit={submit} noValidate className="space-y-4">
        <TextField control={form.control} name="name" label="Nombre" />
        <TextField control={form.control} name="date_from" label="Desde" type="date" />
        <TextField control={form.control} name="date_to" label="Hasta" type="date" />
        <TextField
          control={form.control}
          name="min_visits"
          label="Visitas pagas mínimas"
          inputMode="numeric"
          hint="Trabajos cobrados en esas fechas. Cada cliente entra una sola vez."
        />
        <RewardFields control={form.control} />
        <TextField
          control={form.control}
          name="reward_days"
          label="El premio vence a los (días)"
          inputMode="numeric"
          hint="Vacío: no vence."
        />
        <DialogFormFooter
          formError={formError}
          submitting={form.formState.isSubmitting}
          submitLabel="Crear sorteo"
          onCancel={onCancel}
        />
      </form>
    </Form>
  );
}
