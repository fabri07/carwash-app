import type { components } from "@/types/api.generated";

/** Alias de la Fase 7 (caja) sobre los tipos generados del OpenAPI (ADR-0013). Nada se escribe a mano. */
type Schemas = components["schemas"];

export type CashDay = Schemas["CashDayResponse"];
export type MethodCash = Schemas["MethodCashResponse"];
export type Closing = Schemas["ClosingResponse"];
export type CloseBody = Schemas["CloseBody"];
export type Movement = Schemas["MovementResponse"];
export type MovementKind = Schemas["CashMovementKind"];
export type MovementsPage = Schemas["PaginatedResponse_MovementResponse_"];
export type TipsBag = Schemas["TipsBagResponse"];
export type TipLine = Schemas["TipLineResponse"];
export type Debt = Schemas["DebtResponse"];
export type DebtsPage = Schemas["PaginatedResponse_DebtResponse_"];

export interface MovementFilters {
  from: string;
  to: string;
  payment_method_id?: string;
  kind?: MovementKind;
}
