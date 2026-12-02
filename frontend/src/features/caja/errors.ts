import axios from "axios";

import { apiErrorCode, genericMessage } from "@/lib/errors";

/** Errores de la caja en castellano. El texto del backend viene en inglés: no se muestra. */
export function cajaErrorMessage(e: unknown): string {
  switch (apiErrorCode(e)) {
    case "PAYMENT_METHOD_NOT_FOR_EXPENSE":
      return "Ese medio de pago no está habilitado para egresos. Activalo en Configuración → Medios de pago.";
    case "CLOSING_EXISTS":
      return "Ya hay un cierre de ese medio para ese día. Anulalo primero si hay que corregirlo.";
    case "CONFLICT":
      return "Alguien cambió este cierre mientras tanto. Recargá la pantalla y probá de nuevo.";
    case "NOT_FOUND":
      return "No se encontró el medio de pago o el cierre. Recargá la pantalla.";
    case "VALIDATION_ERROR":
      return "Revisá los datos: los importes no pueden ser negativos y el rango no puede pasar de 93 días.";
    default:
      return axios.isAxiosError(e) && e.response?.status === 403
        ? "No tenés permiso para hacer esto."
        : genericMessage(e);
  }
}
