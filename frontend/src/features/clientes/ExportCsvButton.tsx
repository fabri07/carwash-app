"use client";

import { useState } from "react";
import { Download } from "lucide-react";

import { Button } from "@/components/ui/button";
import { genericMessage } from "@/lib/errors";
import { UTF8_BOM } from "@/lib/csv";
import { exportCustomers } from "./service";

/** Tope de filas del CSV del backend (`X-Truncated`). */
export const EXPORT_ROW_LIMIT = 10_000;

/** Filas de datos de un CSV (sin la cabecera ni la línea vacía final). */
export function csvRowCount(csv: string): number {
  const lines = csv.split("\r\n").filter((l) => l.length > 0);
  return Math.max(0, lines.length - 1);
}

/**
 * Baja el CSV de clientes (lleva teléfonos y patentes: solo con `REPORTES_VER`, lo decide quien lo
 * monta). Avisa si el backend lo cortó en el tope. Si el navegador no puede leer `X-Truncated`
 * (CORS), se estima por la cantidad de filas.
 */
export function ExportCsvButton() {
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState<{ tone: "ok" | "warn" | "error"; text: string } | null>(
    null,
  );

  async function run() {
    setBusy(true);
    setNotice(null);
    try {
      const { csv, truncatedHeader } = await exportCustomers();
      const truncated = truncatedHeader ?? csvRowCount(csv) >= EXPORT_ROW_LIMIT;
      const blob = new Blob([csv.startsWith(UTF8_BOM) ? csv : UTF8_BOM + csv], {
        type: "text/csv;charset=utf-8;",
      });
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = `clientes-${new Date().toISOString().slice(0, 10)}.csv`;
      a.click();
      URL.revokeObjectURL(url);
      setNotice(
        truncated
          ? {
              tone: "warn",
              text: `El archivo quedó incompleto: tiene solo los primeros ${EXPORT_ROW_LIMIT.toLocaleString("es-AR")} clientes.`,
            }
          : { tone: "ok", text: "Listo, se descargó el archivo de clientes." },
      );
    } catch (e) {
      setNotice({ tone: "error", text: genericMessage(e) });
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="flex flex-col items-start gap-1">
      <Button type="button" variant="outline" onClick={run} disabled={busy}>
        <Download aria-hidden="true" />
        {busy ? "Preparando…" : "Exportar CSV"}
      </Button>
      {notice && (
        <p
          role={notice.tone === "ok" ? "status" : "alert"}
          className={
            notice.tone === "ok"
              ? "text-sm text-muted-foreground"
              : "text-sm font-medium text-destructive"
          }
        >
          {notice.text}
        </p>
      )}
    </div>
  );
}
