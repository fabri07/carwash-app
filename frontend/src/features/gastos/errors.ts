import axios from "axios";

import { apiErrorCode, genericMessage } from "@/lib/errors";
import { formatARS } from "@/lib/money";
import type { TipPoolExceeded } from "@/types/api";

/** Errores de gastos, retiros, personal y resumen en castellano (el texto del backend va en inglés). */
export function costosErrorMessage(e: unknown): string {
  switch (apiErrorCode(e)) {
    case "PAYMENT_METHOD_NOT_FOR_EXPENSE":
      return "Ese medio de pago no está habilitado para egresos. Activalo en Configuración → Medios de pago.";
    case "TIP_POOL_EXCEEDED": {
      const left = axios.isAxiosError(e)
        ? (e.response?.data as Partial<TipPoolExceeded> | undefined)?.detail?.available_cents
        : null;
      return left
        ? `Solo quedan ${formatARS(left)} de propinas sin repartir en ese período.`
        : "No quedan propinas sin repartir en ese período.";
    }
    case "CONFLICT":
      return "No se pudo guardar: ya hay una persona con ese nombre, el pago ya salió o el registro cambió. Recargá la pantalla y probá de nuevo.";
    case "NOT_FOUND":
      return "No se encontró el registro. Recargá la pantalla.";
    case "VALIDATION_ERROR":
      return "Revisá los datos: el importe tiene que ser mayor a cero, la fecha no puede ser de más de un día adelante y el rango no puede pasar de los días permitidos.";
    default:
      return axios.isAxiosError(e) && e.response?.status === 403
        ? "No tenés permiso para hacer esto."
        : genericMessage(e);
  }
}
