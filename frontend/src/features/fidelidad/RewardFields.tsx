"use client";

import { useWatch, type Control, type FieldPath, type FieldValues } from "react-hook-form";

import { MoneyField, SelectField, TextField } from "@/features/configuracion/fields";
import { KIND_LABELS } from "./format";
import { useAllServices } from "./useAllServices";

/**
 * Qué se regala. Lo comparten la promo y el regalo a mano; solo se muestra el dato que pide el tipo
 * elegido. Los nombres de campo (`reward_*`) son los de `rewardShape`.
 */
export function RewardFields<T extends FieldValues>({ control }: { control: Control<T> }) {
  const name = (n: string) => n as FieldPath<T>;
  const kind = useWatch({ control, name: name("reward_kind") }) as string;
  const services = useAllServices();
  return (
    <>
      <SelectField
        control={control}
        name={name("reward_kind")}
        label="Premio"
        options={Object.entries(KIND_LABELS).map(([value, label]) => ({ value, label }))}
      />
      {kind === "SERVICIO_GRATIS" && (
        <SelectField
          control={control}
          name={name("reward_service_id")}
          label="Servicio que se regala"
          options={[
            { value: "", label: "Elegí un servicio" },
            ...services.map((s) => ({ value: s.id, label: s.name })),
          ]}
        />
      )}
      {kind === "PORCENTAJE" && (
        <TextField
          control={control}
          name={name("reward_percent")}
          label="Porcentaje de descuento"
          inputMode="decimal"
          placeholder="20"
        />
      )}
      {kind === "MONTO" && (
        <MoneyField control={control} name={name("reward_amount")} label="Importe del descuento" />
      )}
      {kind === "TEXTO" && (
        <TextField
          control={control}
          name={name("reward_text")}
          label="Premio escrito"
          placeholder="Un aromatizante"
          hint="No descuenta plata: se entrega aparte."
        />
      )}
    </>
  );
}
