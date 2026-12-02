/**
 * Alias de los tipos generados para la pantalla de clientes (ADR-0013). Nada se escribe a mano:
 * si un alias deja de compilar, cambió el contrato del backend.
 */
import type { components } from "@/types/api.generated";

type Schemas = components["schemas"];

export type CustomerCard = Schemas["CustomerResponse"];
export type CustomerVehicle = Schemas["CustomerVehicleResponse"];
export type CustomerStats = Schemas["CustomerStatsResponse"];
export type HistoryLine = Schemas["HistoryLineResponse"];
export type VehicleLookup = Schemas["VehicleLookupResponse"];
export type VehicleCard = Schemas["VehicleResponse"];
export type CustomerCreatePayload = Schemas["CustomerCreateBody"];
export type CustomerPatchPayload = Schemas["CustomerPatchBody"];
export type VehiclePatchPayload = Schemas["VehiclePatchBody"];
export type NewVehiclePayload = Schemas["NewVehicleBody"];
export type LinkVehiclePayload = Schemas["LinkVehicleBody"];
export type CustomerPage = Schemas["PaginatedResponse_CustomerResponse_"];
export type HistoryPage = Schemas["PaginatedResponse_HistoryLineResponse_"];
