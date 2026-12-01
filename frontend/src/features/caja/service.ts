import { api } from "@/lib/api";
import type {
  CashDay,
  CloseBody,
  Closing,
  DebtsPage,
  MovementFilters,
  MovementsPage,
  TipsBag,
} from "./types";

/** El tope de filas del CSV del backend (FASE-7-CONTRATO §3.2): con 10.000 filas se asume recortado. */
export const CSV_ROW_CAP = 10_000;

const params = (f: MovementFilters) => ({
  from: f.from,
  to: f.to,
  ...(f.payment_method_id ? { payment_method_id: f.payment_method_id } : {}),
  ...(f.kind ? { kind: f.kind } : {}),
});

export async function getCashDay(date: string): Promise<CashDay> {
  return (await api.get<CashDay>("/cash/day", { params: { date } })).data;
}

export async function listMovements(
  filters: MovementFilters,
  page: { limit: number; offset: number },
): Promise<MovementsPage> {
  return (
    await api.get<MovementsPage>("/cash/movements", { params: { ...params(filters), ...page } })
  ).data;
}

export async function getTips(from: string, to: string): Promise<TipsBag> {
  return (await api.get<TipsBag>("/cash/tips", { params: { from, to } })).data;
}

export async function listDebts(page: { limit: number; offset: number }): Promise<DebtsPage> {
  return (await api.get<DebtsPage>("/cash/debts", { params: page })).data;
}

/** Un cierre es un registro: `Idempotency-Key` obligatoria (reenviar devuelve el mismo cierre). */
export async function closeCash(body: CloseBody, key: string): Promise<Closing> {
  return (await api.post<Closing>("/cash/closings", body, { headers: { "Idempotency-Key": key } }))
    .data;
}

export async function voidClosing(id: string, reason: string): Promise<Closing> {
  return (await api.post<Closing>(`/cash/closings/${id}/void`, { reason })).data;
}

/** Filas de datos de un CSV (sin el encabezado), contando saltos de línea fuera de comillas. */
export function countCsvRows(text: string): number {
  let rows = 0;
  let quoted = false;
  let lineHasData = false;
  for (const ch of text) {
    if (ch === '"') quoted = !quoted;
    if (ch === "\n" && !quoted) {
      if (lineHasData) rows += 1;
      lineHasData = false;
    } else if (ch !== "\r" && ch !== "﻿") {
      lineHasData = true;
    }
  }
  if (lineHasData) rows += 1;
  return Math.max(0, rows - 1);
}

/** `Blob.text()` donde exista; `FileReader` donde no (navegadores viejos). */
/**
 * Con `responseType: "blob"` el cuerpo de un 4xx también llega como Blob: se lo lee y se lo deja como
 * JSON para que `apiErrorCode` encuentre el código (si no, todo error sería "no se pudo descargar").
 */
async function readableBlobError(e: unknown): Promise<unknown> {
  const data = (e as { response?: { data?: unknown } })?.response?.data;
  if (!(data instanceof Blob)) return e;
  try {
    (e as { response: { data: unknown } }).response.data = JSON.parse(await readText(data));
  } catch {
    // cuerpo que no es JSON: se deja como está
  }
  return e;
}

function readText(blob: Blob): Promise<string> {
  if (typeof blob.text === "function") return blob.text();
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result));
    reader.onerror = () => reject(reader.error);
    reader.readAsText(blob);
  });
}

export interface CsvResult {
  blob: Blob;
  /** `true` si el servidor lo recortó al tope (o hay que asumirlo). */
  truncated: boolean;
}

/**
 * CSV de movimientos con los mismos filtros, sin paginar. `X-Truncated` avisa si se recortó; si el
 * navegador no deja leer el encabezado (CORS sin `Access-Control-Expose-Headers`), se infiere de las
 * filas: llegar al tope exacto se trata como recorte, nunca como "completo".
 */
export async function exportMovementsCsv(filters: MovementFilters): Promise<CsvResult> {
  let res;
  try {
    res = await api.get<Blob>("/cash/movements/export.csv", {
      params: params(filters),
      responseType: "blob",
    });
  } catch (e) {
    throw await readableBlobError(e);
  }
  const header = (res.headers as Record<string, unknown> | undefined)?.["x-truncated"];
  if (header === "true") return { blob: res.data, truncated: true };
  if (header === "false") return { blob: res.data, truncated: false };
  const text = await readText(res.data);
  return { blob: res.data, truncated: countCsvRows(text) >= CSV_ROW_CAP };
}
