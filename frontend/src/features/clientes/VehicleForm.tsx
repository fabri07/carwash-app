"use client";

import { useForm } from "react-hook-form";
import { zodResolver } from "@hookform/resolvers/zod";

import { Form } from "@/components/ui/form";
import { DialogFormFooter, TextField } from "@/features/configuracion/fields";
import { useFormSubmit } from "@/hooks/useFormSubmit";
import { toVehiclePatch, vehicleDefaults, vehicleSchema, type VehicleInput } from "./schemas";
import type { CustomerVehicle, VehiclePatchPayload } from "./types";

interface VehicleFormProps {
  vehicle: CustomerVehicle;
  onSubmit: (patch: VehiclePatchPayload) => Promise<void>;
  onCancel: () => void;
}

/** Corrige la patente (el id del auto no cambia) y los datos de texto libre. */
export function VehicleForm({ vehicle, onSubmit, onCancel }: VehicleFormProps) {
  const before = vehicleDefaults(vehicle);
  const form = useForm<VehicleInput>({
    resolver: zodResolver(vehicleSchema),
    defaultValues: before,
  });
  const { onSubmit: submit, formError } = useFormSubmit(form, (v) =>
    onSubmit(toVehiclePatch(v, before)),
  );
  return (
    <Form {...form}>
      <form onSubmit={submit} noValidate className="space-y-4">
        <TextField
          control={form.control}
          name="plate"
          label="Patente"
          placeholder="AB123CD"
          hint="Sin espacios ni guiones. Se guarda en mayúsculas y sin separadores."
        />
        <TextField control={form.control} name="brand_model" label="Marca y modelo" />
        <TextField control={form.control} name="color" label="Color" />
        <DialogFormFooter
          formError={formError}
          submitting={form.formState.isSubmitting}
          submitLabel="Guardar cambios"
          onCancel={onCancel}
        />
      </form>
    </Form>
  );
}
