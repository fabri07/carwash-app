import type { components } from "@/types/api.generated";

/** Alias de la Fase 7B (costos) sobre los tipos generados del OpenAPI (ADR-0013). */
type Schemas = components["schemas"];

export type Expense = Schemas["ExpenseResponse"];
export type ExpenseBody = Schemas["ExpenseBody"];
export type ExpensesPage = Schemas["PaginatedResponse_ExpenseResponse_"];
export type ExpenseCategory = Schemas["ExpenseCategoryResponse"];
export type ExpenseCategoriesPage = Schemas["PaginatedResponse_ExpenseCategoryResponse_"];
export type Withdrawal = Schemas["WithdrawalResponse"];
export type WithdrawalBody = Schemas["WithdrawalBody"];
export type WithdrawalsPage = Schemas["PaginatedResponse_WithdrawalResponse_"];

export interface RangeFilters {
  from: string;
  to: string;
  category?: string;
}
