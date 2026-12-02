import { z } from "zod";

import { customerPhone } from "./format";
import type { CustomerCard, CustomerCreatePayload, CustomerPatchPayload } from "./types";
import type { CustomerVehicle, NewVehiclePayload, VehiclePatchPayload } from "./types";

/** Forma mínima de un email; la validación fina la hace el backend. */
const EMAIL_SHAPE = /^[^\s@]+@[^\s@]+\.[^\s@]+$/;

/** Límites = los de `schemas/crm.py`. El teléfono NO se valida acá: lo normaliza el backend. */
export const customerSchema = z.object({
  name: z.string().trim().min(1, "Falta el nombre").max(80, "Máximo 80 caracteres"),
  phone: z.string().trim().max(40, "Máximo 40 caracteres"),
  email: z
    .string()
    .trim()
    .max(120, "Máximo 120 caracteres")
    .refine((v) => v === "" || EMAIL_SHAPE.test(v), "Email inválido"),
  notes: z.string().trim().max(500, "Máximo 500 caracteres"),
});
export type CustomerInput = z.infer<typeof customerSchema>;

export function customerDefaults(c?: CustomerCard): CustomerInput {
  return {
    name: c?.name ?? "",
    phone: c ? customerPhone(c) : "",
    email: c?.email ?? "",
    notes: c?.notes ?? "",
  };
}

/** Alta: lo vacío no viaja. */
export function toCreatePayload(v: CustomerInput): CustomerCreatePayload {
  const body: CustomerCreatePayload = { name: v.name };
  if (v.phone) body.phone = v.phone;
  if (v.email) body.email = v.email;
  if (v.notes) body.notes = v.notes;
  return body;
}

/** Edición: solo lo que cambió; un campo que se vació viaja como `null` (limpia el dato). */
export function toPatchPayload(v: CustomerInput, before: CustomerInput): CustomerPatchPayload {
  const body: CustomerPatchPayload = {};
  if (v.name !== before.name) body.name = v.name;
  if (v.phone !== before.phone) body.phone = v.phone || null;
  if (v.email !== before.email) body.email = v.email || null;
  if (v.notes !== before.notes) body.notes = v.notes || null;
  return body;
}

export const vehicleSchema = z.object({
  // Vacía es válida: hay autos sin patente (`SIN000`) y hay que poder corregirles el color.
  plate: z.string().trim().max(20, "Máximo 20 caracteres"),
  brand_model: z.string().trim().max(40, "Máximo 40 caracteres"),
  color: z.string().trim().max(40, "Máximo 40 caracteres"),
});
export type VehicleInput = z.infer<typeof vehicleSchema>;

export function vehicleDefaults(v: CustomerVehicle): VehicleInput {
  return { plate: v.plate ?? "", brand_model: v.brand_model ?? "", color: v.color ?? "" };
}

export function toVehiclePatch(v: VehicleInput, before: VehicleInput): VehiclePatchPayload {
  const body: VehiclePatchPayload = {};
  if (v.plate !== before.plate) body.plate = v.plate;
  if (v.brand_model !== before.brand_model) body.brand_model = v.brand_model || null;
  if (v.color !== before.color) body.color = v.color || null;
  return body;
}

/** Alta de un auto nuevo en la ficha: la patente es obligatoria (sin ella no hay con qué deduplicar). */
export const newVehicleSchema = z.object({
  plate: z.string().trim().min(1, "Ingresá la patente").max(20, "Máximo 20 caracteres"),
  brand_model: z.string().trim().max(40, "Máximo 40 caracteres"),
  color: z.string().trim().max(40, "Máximo 40 caracteres"),
});
export type NewVehicleInput = z.infer<typeof newVehicleSchema>;

export const newVehicleDefaults: NewVehicleInput = { plate: "", brand_model: "", color: "" };

export function toNewVehiclePayload(v: NewVehicleInput, isPrimary: boolean): NewVehiclePayload {
  const body: NewVehiclePayload = { plate: v.plate, is_primary: isPrimary };
  if (v.brand_model) body.brand_model = v.brand_model;
  if (v.color) body.color = v.color;
  return body;
}
