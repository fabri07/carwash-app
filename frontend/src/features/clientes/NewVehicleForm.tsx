"use client";

import { useForm } from "react-hook-form";
import { zodResolver } from "@hookform/resolvers/zod";

import { Form } from "@/components/ui/form";
import { DialogFormFooter, TextField } from "@/features/configuracion/fields";
import { useFormSubmit } from "@/hooks/useFormSubmit";
import { newVehicleDefaults, newVehicleSchema, type NewVehicleInput } from "./schemas";

interface NewVehicleFormProps {
  onSubmit: (values: NewVehicleInput) => Promise<void>;
  onCancel: () => void;
}

/** Alta de un auto que todavía no existe: patente obligatoria, marca/modelo y color opcionales. */
export function NewVehicleForm({ onSubmit, onCancel }: NewVehicleFormProps) {
  const form = useForm<NewVehicleInput>({
    resolver: zodResolver(newVehicleSchema),
    defaultValues: newVehicleDefaults,
  });
  const { onSubmit: submit, formError } = useFormSubmit(form, onSubmit);
  return (
    <Form {...form}>
      <form onSubmit={submit} noValidate className="space-y-4">
        <TextField
          control={form.control}
          name="plate"
          label="Patente"
          placeholder="AB123CD"
          hint="Se guarda en mayúsculas y sin separadores. Si ya está cargada, buscala con «Vincular auto»."
        />
        <TextField control={form.control} name="brand_model" label="Marca y modelo (opcional)" />
        <TextField control={form.control} name="color" label="Color (opcional)" />
        <DialogFormFooter
          formError={formError}
          submitting={form.formState.isSubmitting}
          submitLabel="Agregar auto"
          onCancel={onCancel}
        />
      </form>
    </Form>
  );
}
