import { api } from "@/lib/api";
import type { Result } from "./types";

export async function getResult(from: string, to: string): Promise<Result> {
  return (await api.get<Result>("/cash/result", { params: { from, to } })).data;
}

export async function exportResultCsv(from: string, to: string): Promise<Blob> {
  return (
    await api.get<Blob>("/cash/result/export.csv", { params: { from, to }, responseType: "blob" })
  ).data;
}
