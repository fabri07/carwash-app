import { z } from "zod";

/**
 * Schemas de las cargas de costos (ADR-0010). Los textos son los que ve quien carga; los topes son
 * los del backend (`CATEGORY_MAX`, `DESCRIPTION_MAX`, `CONCEPT_MAX`), que igual valida y responde 422.
 */
const day = z.string().regex(/^\d{4}-\d{2}-\d{2}$/, "Elegí la fecha");

/** Centavos enteros (`MoneyInput` emite `null` si lo escrito no se puede leer sin adivinar). */
export const amount = z
  .number()
  .nullable()
  .refine(
    (v) => v !== null && v > 0,
    "Escribí un importe mayor a cero (por ejemplo 20.000 o 1.500,50)",
  );

export const expenseSchema = z.object({
  expense_date: day,
  category: z.string().trim().min(1, "Escribí la categoría").max(40, "Máximo 40 caracteres"),
  description: z.string().trim().max(200, "Máximo 200 caracteres"),
  amount,
  payment_method_id: z.string().min(1, "Elegí de dónde sale"),
});
export type ExpenseInput = z.infer<typeof expenseSchema>;

export const withdrawalSchema = z.object({
  withdrawal_date: day,
  concept: z.string().trim().min(1, "Escribí el concepto").max(200, "Máximo 200 caracteres"),
  amount,
  payment_method_id: z.string().min(1, "Elegí de dónde sale"),
});
export type WithdrawalInput = z.infer<typeof withdrawalSchema>;

export const staffPaymentSchema = z
  .object({
    employee_id: z.string().min(1, "Elegí a la persona"),
    amount,
    period_from: day,
    period_to: day,
    modality: z.enum(["POR_HORA", "POR_DIA", "PORCENTAJE_POR_VEHICULO"]),
    is_tip_share: z.boolean(),
  })
  .refine((v) => v.period_to >= v.period_from, {
    path: ["period_to"],
    message: "El «hasta» no puede ser anterior al «desde»",
  });
export type StaffPaymentInput = z.infer<typeof staffPaymentSchema>;
