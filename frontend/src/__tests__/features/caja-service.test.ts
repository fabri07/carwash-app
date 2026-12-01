/** 7.3 — Servicio de caja: el CSV y su aviso de recorte (el encabezado puede no ser legible por CORS). */
import { api } from "@/lib/api";
import {
  countCsvRows,
  CSV_ROW_CAP,
  exportMovementsCsv,
  listMovements,
} from "@/features/caja/service";

jest.mock("@/lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() } }));
const get = api.get as jest.Mock;

const f = { from: "2026-11-01", to: "2026-11-30" };
const csv = (rows: number) =>
  "﻿Fecha;Importe\r\n" +
  Array.from({ length: rows }, (_, i) => `d${i};"1,00"`).join("\r\n") +
  "\r\n";
const blobOf = (text: string) => new Blob([text], { type: "text/csv" });

describe("countCsvRows", () => {
  it("cuenta filas de datos sin el encabezado, ignorando saltos dentro de comillas", () => {
    expect(countCsvRows(csv(3))).toBe(3);
    expect(countCsvRows('a;b\r\n"x\ny";2\r\n')).toBe(1);
    expect(countCsvRows("")).toBe(0);
    expect(countCsvRows("﻿solo;encabezado")).toBe(0);
  });
});

describe("exportMovementsCsv", () => {
  beforeEach(() => get.mockReset());

  it("respeta X-Truncated: true y false", async () => {
    get.mockResolvedValueOnce({ data: blobOf(csv(2)), headers: { "x-truncated": "true" } });
    expect((await exportMovementsCsv(f)).truncated).toBe(true);
    get.mockResolvedValueOnce({ data: blobOf(csv(2)), headers: { "x-truncated": "false" } });
    expect((await exportMovementsCsv(f)).truncated).toBe(false);
  });

  it("si el encabezado no es legible, infiere el recorte del tope de filas", async () => {
    get.mockResolvedValueOnce({ data: blobOf(csv(5)), headers: {} });
    expect((await exportMovementsCsv(f)).truncated).toBe(false);
    get.mockResolvedValueOnce({ data: blobOf(csv(CSV_ROW_CAP)), headers: {} });
    expect((await exportMovementsCsv(f)).truncated).toBe(true);
  });

  it("manda los mismos filtros y pide un blob", async () => {
    get.mockResolvedValueOnce({ data: blobOf(csv(1)), headers: { "x-truncated": "false" } });
    await exportMovementsCsv({ ...f, kind: "PROPINA", payment_method_id: "m1" });
    expect(get).toHaveBeenCalledWith("/cash/movements/export.csv", {
      params: { ...f, kind: "PROPINA", payment_method_id: "m1" },
      responseType: "blob",
    });
  });
});

describe("listMovements", () => {
  it("omite los filtros vacíos", async () => {
    get.mockResolvedValueOnce({ data: { items: [] } });
    await listMovements(f, { limit: 25, offset: 0 });
    expect(get).toHaveBeenCalledWith("/cash/movements", { params: { ...f, limit: 25, offset: 0 } });
  });
});
