import { api } from "@/lib/api";
import type {
  ExpenseBody,
  ExpenseCategoriesPage,
  Expense,
  ExpensesPage,
  RangeFilters,
  Withdrawal,
  WithdrawalBody,
  WithdrawalsPage,
} from "./types";

type Page = { limit: number; offset: number };

/** Un gasto es un registro: `Idempotency-Key` obligatoria (reenviar devuelve el mismo gasto). */
export async function createExpense(body: ExpenseBody, key: string): Promise<Expense> {
  return (await api.post<Expense>("/expenses", body, { headers: { "Idempotency-Key": key } })).data;
}

export async function listExpenses(f: RangeFilters, page: Page): Promise<ExpensesPage> {
  return (
    await api.get<ExpensesPage>("/expenses", {
      params: { from: f.from, to: f.to, ...(f.category ? { category: f.category } : {}), ...page },
    })
  ).data;
}

export async function listExpenseCategories(page: Page): Promise<ExpenseCategoriesPage> {
  return (await api.get<ExpenseCategoriesPage>("/expenses/categories", { params: page })).data;
}

export async function voidExpense(id: string, reason: string): Promise<Expense> {
  return (await api.post<Expense>(`/expenses/${id}/void`, { reason })).data;
}

export async function createWithdrawal(body: WithdrawalBody, key: string): Promise<Withdrawal> {
  return (await api.post<Withdrawal>("/withdrawals", body, { headers: { "Idempotency-Key": key } }))
    .data;
}

export async function listWithdrawals(
  f: Pick<RangeFilters, "from" | "to">,
  page: Page,
): Promise<WithdrawalsPage> {
  return (await api.get<WithdrawalsPage>("/withdrawals", { params: { ...f, ...page } })).data;
}

export async function voidWithdrawal(id: string, reason: string): Promise<Withdrawal> {
  return (await api.post<Withdrawal>(`/withdrawals/${id}/void`, { reason })).data;
}

/** CSV de los gastos del filtro (el servidor topa en 10.000 filas y avisa con `X-Truncated`). */
export async function exportExpensesCsv(
  f: RangeFilters,
): Promise<{ blob: Blob; truncated: boolean }> {
  const res = await api.get<Blob>("/expenses/export.csv", {
    params: { from: f.from, to: f.to, ...(f.category ? { category: f.category } : {}) },
    responseType: "blob",
  });
  const header = (res.headers as Record<string, unknown> | undefined)?.["x-truncated"];
  return { blob: res.data, truncated: header !== "false" };
}
