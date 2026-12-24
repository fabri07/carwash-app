"use client";

import { useState } from "react";
import { useForm, useWatch } from "react-hook-form";
import { zodResolver } from "@hookform/resolvers/zod";

import { Form } from "@/components/ui/form";
import { DialogFormFooter, SwitchField, TextField } from "@/features/configuracion/fields";
import { useFormSubmit } from "@/hooks/useFormSubmit";
import { CustomerPicker } from "./CustomerPicker";
import { RewardFields } from "./RewardFields";
import { grantDefaults, grantSchema, type GrantInput } from "./schemas";

/** Un regalo a un cliente, o un vale que se canjea con su código. */
export function GrantRewardForm({
  customerId,
  onSubmit,
  onCancel,
}: {
  /** Desde la ficha del cliente ya viene elegido. */
  customerId?: string;
  onSubmit: (values: GrantInput) => Promise<void>;
  onCancel: () => void;
}) {
  const form = useForm<GrantInput>({
    resolver: zodResolver(grantSchema),
    defaultValues: grantDefaults(customerId),
  });
  const { onSubmit: submit, formError } = useFormSubmit(form, onSubmit);
  const [picked, setPicked] = useState<string | null>(null);
  const chosen = useWatch({ control: form.control, name: "customer_id" });
  const error = form.formState.errors.customer_id?.message;
  const isVoucher = useWatch({ control: form.control, name: "transferable" });

  return (
    <Form {...form}>
      <form onSubmit={submit} noValidate className="space-y-4">
        {!customerId && (
          <div className="space-y-2">
            <CustomerPicker
              label={isVoucher ? "Buscar cliente (opcional)" : "Buscar cliente"}
              selected={chosen ? picked : null}
              onPick={(id, name) => {
                form.setValue("customer_id", id, { shouldValidate: true });
                setPicked(name);
              }}
              onClear={() => form.setValue("customer_id", "")}
            />
            {error && (
              <p role="alert" className="text-sm font-medium text-destructive">
                {error}
              </p>
            )}
          </div>
        )}
        <SwitchField
          control={form.control}
          name="transferable"
          label="Es un vale"
          hint="Lo puede usar quien tenga el código."
        />
        <RewardFields control={form.control} />
        <TextField control={form.control} name="expires_on" label="Vence el" type="date" />
        <TextField control={form.control} name="reason" label="Motivo" />
        <DialogFormFooter
          formError={formError}
          submitting={form.formState.isSubmitting}
          submitLabel="Regalar"
          onCancel={onCancel}
        />
      </form>
    </Form>
  );
}
