"use client";

import { useEffect } from "react";
import { useForm, useWatch } from "react-hook-form";
import { zodResolver } from "@hookform/resolvers/zod";

import { Checkbox } from "@/components/ui/checkbox";
import { Form } from "@/components/ui/form";
import {
  DialogFormFooter,
  MoneyField,
  SelectField,
  SwitchField,
  TextField,
} from "@/features/configuracion/fields";
import { useFormSubmit } from "@/hooks/useFormSubmit";
import { EARN_LABELS } from "./format";
import { RewardFields } from "./RewardFields";
import { promoDefaults, promoSchema, type PromoInput } from "./schemas";
import type { Promo } from "./types";
import { useAllServices } from "./useAllServices";

/** Alta y edición de una promo. Cómo se gana (`earn_type`) no se cambia después de creada. */
export function PromoForm({
  promo,
  onSubmit,
  onCancel,
}: {
  promo?: Promo;
  onSubmit: (values: PromoInput) => Promise<void>;
  onCancel: () => void;
}) {
  const form = useForm<PromoInput>({
    resolver: zodResolver(promoSchema),
    defaultValues: promoDefaults(promo),
  });
  const { onSubmit: submit, formError } = useFormSubmit(form, onSubmit);
  const earnType = useWatch({ control: form.control, name: "earn_type" });
  const selected = useWatch({ control: form.control, name: "service_ids" });
  const services = useAllServices();
  // Un servicio anulado sigue en la promo y el servidor lo rechaza: se muestra para sacarlo.
  const removed = services.length
    ? selected.filter((id) => !services.some((s) => s.id === id))
    : [];
  // El de regalo, en cambio, no se puede dejar: se vacía para que haya que elegir otro.
  const gift = useWatch({ control: form.control, name: "reward_service_id" });
  const rewardKind = useWatch({ control: form.control, name: "reward_kind" });
  const giftRemoved =
    services.length > 0 &&
    Boolean(promo?.rule.reward_service_id) &&
    !services.some((s) => s.id === promo?.rule.reward_service_id);
  useEffect(() => {
    if (giftRemoved && gift === promo?.rule.reward_service_id) {
      form.setValue("reward_service_id", "");
    }
  }, [form, gift, giftRemoved, promo]);

  function toggle(id: string, on: boolean) {
    form.setValue("service_ids", on ? [...selected, id] : selected.filter((s) => s !== id), {
      shouldDirty: true,
    });
  }

  return (
    <Form {...form}>
      <form onSubmit={submit} noValidate className="space-y-4">
        <TextField control={form.control} name="name" label="Nombre" placeholder="4 lavados + 1" />
        {!promo && (
          <SelectField
            control={form.control}
            name="earn_type"
            label="Cómo se gana"
            options={Object.entries(EARN_LABELS).map(([value, label]) => ({ value, label }))}
          />
        )}
        {earnType === "VISITAS" ? (
          <TextField
            control={form.control}
            name="visits"
            label="Visitas para ganar el premio"
            inputMode="numeric"
          />
        ) : (
          <MoneyField control={form.control} name="amount" label="Plata gastada para ganar" />
        )}
        <fieldset className="space-y-2">
          <legend className="text-sm font-medium">Servicios que cuentan</legend>
          <p className="text-xs text-muted-foreground">Sin marcar ninguno, cuentan todos.</p>
          <div className="max-h-40 space-y-1 overflow-y-auto rounded-lg border p-2">
            {removed.map((id) => (
              <label key={id} className="flex min-h-touch items-center gap-2 text-sm">
                <Checkbox checked onCheckedChange={() => toggle(id, false)} />
                Servicio anulado (desmarcalo para poder guardar)
              </label>
            ))}
            {services.map((s) => (
              <label key={s.id} className="flex min-h-touch items-center gap-2 text-sm">
                <Checkbox
                  checked={selected.includes(s.id)}
                  onCheckedChange={(on) => toggle(s.id, on === true)}
                />
                {s.name}
              </label>
            ))}
          </div>
        </fieldset>
        <RewardFields control={form.control} />
        {giftRemoved && !gift && rewardKind === "SERVICIO_GRATIS" && (
          <p role="status" className="text-sm text-destructive">
            El servicio que se regalaba fue anulado: elegí otro.
          </p>
        )}
        <TextField
          control={form.control}
          name="card_days"
          label="La tarjeta vence a los (días)"
          inputMode="numeric"
          hint="Vacío: no vence."
        />
        <TextField
          control={form.control}
          name="reward_days"
          label="El premio vence a los (días)"
          inputMode="numeric"
          hint="Vacío: no vence."
        />
        {!promo && (
          <SwitchField
            control={form.control}
            name="active"
            label="Activarla ahora"
            hint="Cuenta desde este momento."
          />
        )}
        <DialogFormFooter
          formError={formError}
          submitting={form.formState.isSubmitting}
          submitLabel={promo ? "Guardar cambios" : "Crear promo"}
          onCancel={onCancel}
        />
      </form>
    </Form>
  );
}
