import { api } from "@/lib/api";
import type {
  CustomerCard,
  CustomerCreatePayload,
  CustomerPage,
  CustomerPatchPayload,
  HistoryPage,
  NewVehiclePayload,
  VehicleCard,
  VehicleLookup,
  VehiclePatchPayload,
} from "./types";

/**
 * Clientes y vehículos (FASE-7-CONTRATO §3.3). Leer: `CLIENTES_VER`; escribir: `CLIENTES_EDITAR`;
 * exportar: `REPORTES_VER`. Son mutaciones normales (no van por la cola offline): no son parte de
 * operar un lavado sin señal.
 */

export interface CustomerSearchParams {
  q: string;
  limit: number;
  offset: number;
}

export async function searchCustomers(p: CustomerSearchParams): Promise<CustomerPage> {
  // Un `q` vacío no viaja: el backend lista todos por nombre.
  const params: Record<string, string | number> = { limit: p.limit, offset: p.offset };
  if (p.q.trim()) params.q = p.q.trim();
  return (await api.get<CustomerPage>("/customers", { params })).data;
}

export async function getCustomer(id: string): Promise<CustomerCard> {
  return (await api.get<CustomerCard>(`/customers/${id}`)).data;
}

export async function customerHistory(
  id: string,
  p: { limit: number; offset: number },
): Promise<HistoryPage> {
  return (await api.get<HistoryPage>(`/customers/${id}/jobs`, { params: p })).data;
}

export async function createCustomer(body: CustomerCreatePayload): Promise<CustomerCard> {
  return (await api.post<CustomerCard>("/customers", body)).data;
}

export async function updateCustomer(
  id: string,
  body: CustomerPatchPayload,
): Promise<CustomerCard> {
  return (await api.patch<CustomerCard>(`/customers/${id}`, body)).data;
}

export async function lookupVehicle(plate: string): Promise<VehicleLookup> {
  return (await api.get<VehicleLookup>("/vehicles/lookup", { params: { plate } })).data;
}

export async function updateVehicle(id: string, body: VehiclePatchPayload): Promise<VehicleCard> {
  return (await api.patch<VehicleCard>(`/vehicles/${id}`, body)).data;
}

export async function linkVehicle(
  customerId: string,
  vehicleId: string,
  isPrimary: boolean,
): Promise<CustomerCard> {
  return (
    await api.post<CustomerCard>(`/customers/${customerId}/vehicles`, {
      vehicle_id: vehicleId,
      is_primary: isPrimary,
    })
  ).data;
}

/** Alta de un auto nuevo desde la ficha: lo crea y lo vincula (409 `PLATE_TAKEN` si ya existe). */
export async function addVehicle(
  customerId: string,
  body: NewVehiclePayload,
): Promise<CustomerCard> {
  return (await api.post<CustomerCard>(`/customers/${customerId}/vehicles/new`, body)).data;
}

export async function unlinkVehicle(customerId: string, vehicleId: string): Promise<void> {
  await api.delete(`/customers/${customerId}/vehicles/${vehicleId}`);
}

/** El CSV completo (con BOM) y si el backend lo cortó en el tope de filas. */
export interface CustomersExport {
  csv: string;
  /** `null`: el navegador no pudo leer `X-Truncated` (CORS); se estima por la cantidad de filas. */
  truncatedHeader: boolean | null;
}

export async function exportCustomers(): Promise<CustomersExport> {
  const res = await api.get<string>("/customers/export.csv", { responseType: "text" });
  const h = (res.headers as Record<string, unknown> | undefined)?.["x-truncated"];
  return { csv: res.data, truncatedHeader: h === "true" ? true : h === "false" ? false : null };
}
