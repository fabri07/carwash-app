import { localDate } from "@/lib/agenda";
import { apiErrorCode, genericMessage, type FieldError } from "@/lib/errors";

/**
 * `+5491144445555` → `+54 9 11 4444-5555`. Solo para mostrar: el backend guarda E.164 y normaliza
 * lo que se tipea. Un número que no tiene la forma de un móvil argentino se muestra como vino.
 * El código de área es de 2 cifras en el 11 (AMBA) y de 3 en el resto: es una aproximación de
 * lectura, no una validación.
 */
export function formatPhone(e164: string | null | undefined): string {
  if (!e164) return "";
  const m = /^\+549(\d{10})$/.exec(e164);
  if (!m) return e164;
  const national = m[1]!;
  const area = national.startsWith("11") ? 2 : 3;
  const rest = national.slice(area);
  return `+54 9 ${national.slice(0, area)} ${rest.slice(0, rest.length - 4)}-${rest.slice(-4)}`;
}

/** Lo que se muestra como teléfono de un cliente: el E.164 legible, o lo tipeado, o nada. */
export function customerPhone(c: { phone_e164: string | null; phone_raw?: string | null }): string {
  return formatPhone(c.phone_e164) || c.phone_raw || "";
}

/** `2026-11-23T13:05:00Z` → `23/11/2026`, en la zona del negocio. */
export function formatDate(iso: string, timeZone: string): string {
  const day = localDate(new Date(iso), timeZone);
  return `${day.slice(8, 10)}/${day.slice(5, 7)}/${day.slice(0, 4)}`;
}

/** Texto de la patente: en mayúsculas y sin separadores raros. El backend la normaliza igual. */
export function formatPlate(plate: string | null | undefined): string {
  return plate ? plate.toUpperCase() : "Sin patente";
}

/** Marca y modelo, o color si es lo único que hay. */
export function vehicleLabel(v: { brand_model: string | null; color: string | null }): string {
  return [v.brand_model, v.color].filter(Boolean).join(" · ");
}

/** Errores de clientes y vehículos: los 409 van al campo que los causó. */
export function customerError(e: unknown): FieldError {
  switch (apiErrorCode(e)) {
    case "PHONE_TAKEN":
      return {
        field: "phone",
        message:
          "Ese teléfono ya es de otro cliente. Los clientes no se fusionan: corregí el número o el otro cliente a mano.",
      };
    case "INVALID_PHONE":
      return {
        field: "phone",
        message: "No parece un celular argentino. Probá con el código de área, sin 0 ni 15.",
      };
    case "PLATE_TAKEN":
      return {
        field: "plate",
        message: "Esa patente ya es de otro auto. Revisá que no esté cargada dos veces.",
      };
    default:
      return { field: null, message: genericMessage(e) };
  }
}
