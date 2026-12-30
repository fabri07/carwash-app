/**
 * Slugs que ningún negocio puede usar (FASE-5-CONTRATO §3.8): chocarían con una
 * ruta del sistema. Espejo de `RESERVED_SLUGS` de `backend/app/domain/slug.py`:
 * un test del backend compara las dos listas, y uno del front verifica que cada
 * carpeta de primer nivel de `src/app/(grupo)/` y de `public/` esté acá.
 */
export const RESERVED_SLUGS: readonly string[] = [
  "admin",
  "agenda",
  "api",
  "app",
  "auth",
  "caja",
  "cambiar-clave",
  "catalogo",
  "clientes",
  "configuracion",
  "dashboard",
  "debug",
  "empleados",
  "fidelidad",
  "gastos",
  "health",
  "icons",
  "login",
  "logout",
  "onboarding",
  "operacion",
  "privacidad",
  "ready",
  "register",
  "registro",
  "reservas",
  "resumen",
  "static",
  "turnos",
  "v1",
  "www",
];

export function isReservedSlug(slug: string): boolean {
  return RESERVED_SLUGS.includes(slug.trim().toLowerCase());
}
