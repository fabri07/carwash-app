import { render, screen, waitFor, within } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import userEvent from "@testing-library/user-event";
import {
  AxiosError,
  AxiosHeaders,
  type AxiosResponse,
  type InternalAxiosRequestConfig,
} from "axios";

import { ClientesPageClient } from "@/features/clientes/ClientesPageClient";
import { CustomerPageClient } from "@/features/clientes/CustomerPageClient";
import { csvRowCount } from "@/features/clientes/ExportCsvButton";
import { formatPhone } from "@/features/clientes/format";
import * as service from "@/features/clientes/service";
import type {
  CustomerCard,
  CustomerPage,
  CustomerVehicle,
  HistoryLine,
  HistoryPage,
} from "@/features/clientes/types";
import { undersizedControls } from "@/features/operacion/touch";
import { findSmallTouchTargets } from "@/lib/touchTargets";
import { getSettings } from "@/services/config.service";
import { useAuthStore } from "@/stores/authStore";
import type { PermissionCode } from "@/types/api";

const push = jest.fn();
const replace = jest.fn();
let searchParams = new URLSearchParams();

jest.mock("next/navigation", () => ({
  useRouter: () => ({ push, replace }),
  useSearchParams: () => searchParams,
}));
jest.mock("@/features/clientes/service");
// La fidelidad de la ficha se prueba en `fidelidad.test.tsx`.
jest.mock("@/features/fidelidad/CustomerLoyaltySection", () => ({
  CustomerLoyaltySection: () => null,
}));
jest.mock("@/services/config.service", () => ({
  getSettings: jest.fn().mockResolvedValue({ timezone: "America/Argentina/Cordoba" }),
  resourcesApi: { list: jest.fn() },
  paymentMethodsApi: { list: jest.fn() },
  vehicleSizesApi: { list: jest.fn() },
}));

jest.setTimeout(30_000);

// Radix (dialog) usa APIs de puntero que jsdom no trae.
beforeAll(() => {
  Element.prototype.hasPointerCapture = () => false;
  Element.prototype.releasePointerCapture = () => undefined;
  Element.prototype.setPointerCapture = () => undefined;
  global.ResizeObserver = class {
    observe() {}
    unobserve() {}
    disconnect() {}
  };
});

const config = { headers: new AxiosHeaders() } as InternalAxiosRequestConfig;
function apiError(status: number, code: string) {
  const response = {
    status,
    data: { detail: { code, message: "x" } },
    statusText: "",
    headers: {},
    config,
  } as AxiosResponse;
  return new AxiosError("x", "ERR_BAD_REQUEST", config, null, response);
}

const owner = {
  id: "u1",
  email: "dueno@ejemplo.invalid",
  username: null,
  role: "OWNER" as const,
  tenant_id: "t1",
  permission_profile_id: null,
};
const staff = { ...owner, id: "u2", role: "STAFF" as const };

function as(user: typeof owner | typeof staff, permissions: PermissionCode[] = []) {
  useAuthStore.setState({ user, permissions, permissionsLoaded: true });
}

function vehicle(over: Partial<CustomerVehicle> = {}): CustomerVehicle {
  return {
    id: "v1",
    plate: "AB123CD",
    plate_format: "MERCOSUR",
    vehicle_size_id: null,
    make_id: null,
    model_id: null,
    color_id: null,
    brand_model: "Toyota Hilux",
    color: "Gris",
    notes: null,
    is_primary: true,
    ...over,
  };
}

function card(over: Partial<CustomerCard> = {}): CustomerCard {
  return {
    id: "c1",
    name: "Ana Pérez",
    phone_e164: "+5491144445555",
    phone_raw: "1144445555",
    email: "ana@ejemplo.invalid",
    notes: null,
    acquisition_channel: null,
    vehicles: [vehicle()],
    stats: {
      washes: 7,
      invoiced_cents: 1_234_500,
      last_visit_at: "2026-11-20T15:00:00Z",
      debt_cents: 0,
    },
    ...over,
  };
}

function page(items: CustomerCard[], total = items.length, offset = 0): CustomerPage {
  return { items, total, limit: 25, offset, has_more: offset + items.length < total };
}

function line(over: Partial<HistoryLine> = {}): HistoryLine {
  return {
    job_id: "j1",
    status: "RETIRADO",
    date: "2026-11-20T15:00:00Z",
    services: ["Lavado completo"],
    vehicle_plate: "AB123CD",
    total_cents: 2_000_000,
    paid_cents: 2_000_000,
    balance_cents: 0,
    ...over,
  };
}

function history(items: HistoryLine[]): HistoryPage {
  return { items, total: items.length, limit: 10, offset: 0, has_more: false };
}

function renderUi(ui: React.ReactElement) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={qc}>{ui}</QueryClientProvider>);
}

const api = jest.mocked(service);

/** Todo control mide 44 px de alto; los que no tienen texto (íconos), también de ancho. */
function expectBig() {
  expect(undersizedControls(document.body).map((e) => e.outerHTML.slice(0, 120))).toEqual([]);
  const narrow = findSmallTouchTargets(document.body).filter((e) => !(e.textContent ?? "").trim());
  expect(narrow.map((e) => e.outerHTML.slice(0, 120))).toEqual([]);
}

beforeEach(() => {
  jest.resetAllMocks();
  push.mockReset();
  replace.mockReset();
  searchParams = new URLSearchParams();
  as(owner);
  // jsdom no navega: la descarga del CSV es un `a.click()`.
  jest.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => undefined);
  jest.mocked(getSettings).mockResolvedValue({ timezone: "America/Argentina/Cordoba" } as never);
  api.searchCustomers.mockResolvedValue(page([card()]));
  api.getCustomer.mockResolvedValue(card());
  api.customerHistory.mockResolvedValue(history([line()]));
});

describe("buscador", () => {
  it.each([
    ["patente", "AB123CD"],
    ["teléfono", "1144445555"],
    ["nombre", "Pérez"],
  ])("busca por %s con lo que viene en la URL y muestra al cliente", async (_k, q) => {
    searchParams = new URLSearchParams({ q });
    renderUi(<ClientesPageClient />);
    const link = await screen.findByRole("link", { name: /Ana Pérez/ });
    expect(link).toHaveAttribute("href", "/clientes/c1");
    expect(api.searchCustomers).toHaveBeenCalledWith({ q, limit: 25, offset: 0 });
    // Teléfono legible, patente y plata en pesos.
    expect(within(link).getByText("+54 9 11 4444-5555")).toBeInTheDocument();
    expect(within(link).getByText("AB123CD")).toBeInTheDocument();
    expect(within(link).getByText("$ 12.345,00")).toBeInTheDocument();
  });

  it("al tipear, la búsqueda va a la URL (con debounce)", async () => {
    renderUi(<ClientesPageClient />);
    await screen.findByRole("link", { name: /Ana Pérez/ });
    await userEvent.type(screen.getByRole("searchbox", { name: "Buscar cliente" }), "AB1");
    await waitFor(() => expect(replace).toHaveBeenCalledWith("/clientes?q=AB1"));
    expect(replace).toHaveBeenCalledTimes(1);
  });

  it("la página va a la URL y se pide con su offset", async () => {
    searchParams = new URLSearchParams({ q: "ana", page: "2" });
    api.searchCustomers.mockResolvedValue(page([card()], 40, 25));
    renderUi(<ClientesPageClient />);
    await screen.findByRole("link", { name: /Ana Pérez/ });
    expect(api.searchCustomers).toHaveBeenCalledWith({ q: "ana", limit: 25, offset: 25 });
    expect(screen.getByText("Mostrando 26–26 de 40")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Página anterior" }));
    expect(replace).toHaveBeenCalledWith("/clientes?q=ana");
  });

  it("una página basura en la URL es la primera", async () => {
    searchParams = new URLSearchParams({ page: "-3abc" });
    renderUi(<ClientesPageClient />);
    await screen.findByRole("link", { name: /Ana Pérez/ });
    expect(api.searchCustomers).toHaveBeenCalledWith({ q: "", limit: 25, offset: 0 });
  });

  it("sin resultados explica qué buscar y ofrece crear al que edita", async () => {
    searchParams = new URLSearchParams({ q: "ZZ999ZZ" });
    api.searchCustomers.mockResolvedValue(page([]));
    renderUi(<ClientesPageClient />);
    expect(await screen.findByText("No encontramos a nadie con «ZZ999ZZ»")).toBeInTheDocument();
    expect(screen.getAllByRole("button", { name: /Crear cliente|Nuevo cliente/ })).not.toHaveLength(
      0,
    );
  });

  it("sin clientes todavía lo dice distinto", async () => {
    api.searchCustomers.mockResolvedValue(page([]));
    renderUi(<ClientesPageClient />);
    expect(await screen.findByText("Todavía no hay clientes")).toBeInTheDocument();
  });

  it("un error de red muestra el aviso y reintenta", async () => {
    api.searchCustomers.mockRejectedValueOnce(new Error("boom"));
    renderUi(<ClientesPageClient />);
    expect(await screen.findByRole("alert")).toHaveTextContent("No pudimos buscar clientes");
    await userEvent.click(screen.getByRole("button", { name: "Reintentar" }));
    expect(await screen.findByRole("link", { name: /Ana Pérez/ })).toBeInTheDocument();
  });

  it("sin CLIENTES_VER no se ve nada", () => {
    as(staff, ["AGENDA_VER"]);
    renderUi(<ClientesPageClient />);
    expect(screen.getByText("No tenés acceso a clientes")).toBeInTheDocument();
    expect(api.searchCustomers).not.toHaveBeenCalled();
  });

  it("solo ve las acciones de su rol", async () => {
    as(staff, ["CLIENTES_VER"]);
    renderUi(<ClientesPageClient />);
    await screen.findByRole("link", { name: /Ana Pérez/ });
    expect(screen.queryByRole("button", { name: /Nuevo cliente/ })).toBeNull();
    expect(screen.queryByRole("button", { name: /Exportar CSV/ })).toBeNull();
  });

  it("con REPORTES_VER exporta y avisa si el CSV quedó cortado", async () => {
    URL.createObjectURL = jest.fn(() => "blob:x");
    URL.revokeObjectURL = jest.fn();
    api.exportCustomers.mockResolvedValue({ csv: "a\r\nb\r\n", truncatedHeader: true });
    as(staff, ["CLIENTES_VER", "REPORTES_VER"]);
    renderUi(<ClientesPageClient />);
    await userEvent.click(await screen.findByRole("button", { name: /Exportar CSV/ }));
    expect(await screen.findByRole("alert")).toHaveTextContent("quedó incompleto");
    expect(URL.createObjectURL).toHaveBeenCalled();
  });

  it("exportar sin recorte avisa que está completo; si el header no se lee, cuenta filas", async () => {
    URL.createObjectURL = jest.fn(() => "blob:x");
    URL.revokeObjectURL = jest.fn();
    api.exportCustomers.mockResolvedValue({ csv: "a\r\nb\r\n", truncatedHeader: null });
    renderUi(<ClientesPageClient />);
    await userEvent.click(await screen.findByRole("button", { name: /Exportar CSV/ }));
    expect(await screen.findByRole("status")).toHaveTextContent("se descargó");
    const big = "h\r\n" + "x\r\n".repeat(10_000);
    expect(csvRowCount(big)).toBe(10_000);
    expect(csvRowCount("")).toBe(0);
  });

  it("un error al exportar se muestra", async () => {
    api.exportCustomers.mockRejectedValue(apiError(403, "FORBIDDEN"));
    renderUi(<ClientesPageClient />);
    await userEvent.click(await screen.findByRole("button", { name: /Exportar CSV/ }));
    expect(await screen.findByRole("alert")).toHaveTextContent("No tenés permiso");
  });

  it("alta: crea y abre la ficha; PHONE_TAKEN explica que no se fusionan", async () => {
    api.createCustomer
      .mockRejectedValueOnce(apiError(409, "PHONE_TAKEN"))
      .mockResolvedValueOnce(card({ id: "c9", name: "Beto Gómez" }));
    renderUi(<ClientesPageClient />);
    await userEvent.click(await screen.findByRole("button", { name: /Nuevo cliente/ }));
    const dialog = await screen.findByRole("dialog");
    await userEvent.type(within(dialog).getByLabelText("Nombre"), "Beto Gómez");
    await userEvent.type(within(dialog).getByLabelText("Teléfono"), "1144445555");
    await userEvent.click(within(dialog).getByRole("button", { name: "Crear cliente" }));
    expect(await within(dialog).findByText(/no se fusionan/)).toBeInTheDocument();
    expect(api.createCustomer).toHaveBeenCalledWith({ name: "Beto Gómez", phone: "1144445555" });
    await userEvent.click(within(dialog).getByRole("button", { name: "Crear cliente" }));
    await waitFor(() => expect(push).toHaveBeenCalledWith("/clientes/c9"));
  });

  it("el alta pide el nombre y valida el email", async () => {
    renderUi(<ClientesPageClient />);
    await userEvent.click(await screen.findByRole("button", { name: /Nuevo cliente/ }));
    const dialog = await screen.findByRole("dialog");
    await userEvent.type(within(dialog).getByLabelText(/Email/), "no-es-email");
    await userEvent.click(within(dialog).getByRole("button", { name: "Crear cliente" }));
    expect(await within(dialog).findByText("Falta el nombre")).toBeInTheDocument();
    expect(within(dialog).getByText("Email inválido")).toBeInTheDocument();
    expect(api.createCustomer).not.toHaveBeenCalled();
  });

  it("un teléfono inválido (422) se explica en el campo", async () => {
    api.createCustomer.mockRejectedValue(apiError(422, "INVALID_PHONE"));
    renderUi(<ClientesPageClient />);
    await userEvent.click(await screen.findByRole("button", { name: /Nuevo cliente/ }));
    const dialog = await screen.findByRole("dialog");
    await userEvent.type(within(dialog).getByLabelText("Nombre"), "Beto");
    await userEvent.type(within(dialog).getByLabelText("Teléfono"), "123");
    await userEvent.click(within(dialog).getByRole("button", { name: "Crear cliente" }));
    expect(await within(dialog).findByText(/No parece un celular argentino/)).toBeInTheDocument();
  });

  it("cumple el piso táctil de 44 px", async () => {
    renderUi(<ClientesPageClient />);
    await screen.findByRole("link", { name: /Ana Pérez/ });
    expectBig();
  });
});

describe("ficha", () => {
  it("muestra datos, autos con el principal, estadísticas e historial", async () => {
    api.getCustomer.mockResolvedValue(
      card({
        vehicles: [vehicle(), vehicle({ id: "v2", plate: "XY987ZT", is_primary: false })],
        stats: {
          washes: 7,
          invoiced_cents: 1_234_500,
          last_visit_at: "2026-11-20T15:00:00Z",
          debt_cents: 500_000,
        },
      }),
    );
    api.customerHistory.mockResolvedValue(
      history([line({ status: "FINALIZADO", paid_cents: 1_500_000, balance_cents: 500_000 })]),
    );
    renderUi(<CustomerPageClient id="c1" />);
    expect(await screen.findByRole("heading", { name: "Ana Pérez" })).toBeInTheDocument();
    expect(screen.getByText("+54 9 11 4444-5555")).toBeInTheDocument();
    const stats = screen.getByLabelText("Estadísticas");
    expect(within(stats).getByText("7")).toBeInTheDocument();
    expect(within(stats).getByText("$ 12.345,00")).toBeInTheDocument();
    expect(within(stats).getByText("20/11/2026")).toBeInTheDocument();
    expect(screen.getByRole("status")).toHaveTextContent("Debe $ 5.000,00");
    const cars = screen.getByLabelText("Autos del cliente");
    expect(within(cars).getAllByRole("listitem")).toHaveLength(2);
    expect(within(cars).getAllByText("Principal")).toHaveLength(2); // badge + botón del otro auto
    const hist = await screen.findByLabelText("Historial de trabajos");
    expect(within(hist).getByText("Lavado completo", { exact: false })).toBeInTheDocument();
    expect(within(hist).getByText("$ 5.000,00")).toBeInTheDocument();
  });

  it("un cliente sin trabajos ni autos muestra ceros, no errores", async () => {
    api.getCustomer.mockResolvedValue(
      card({
        vehicles: [],
        stats: { washes: 0, invoiced_cents: 0, last_visit_at: null, debt_cents: 0 },
      }),
    );
    api.customerHistory.mockResolvedValue(history([]));
    renderUi(<CustomerPageClient id="c1" />);
    expect(await screen.findByText("Sin lavados")).toBeInTheDocument();
    expect(screen.getByText("No tiene autos vinculados.")).toBeInTheDocument();
    expect(await screen.findByText("Todavía no tiene trabajos.")).toBeInTheDocument();
    expect(screen.queryByRole("status")).toBeNull();
  });

  it("un cliente ajeno o inexistente (404) no filtra nada", async () => {
    api.getCustomer.mockRejectedValue(apiError(404, "NOT_FOUND"));
    renderUi(<CustomerPageClient id="zz" />);
    expect(await screen.findByText("No encontramos a ese cliente")).toBeInTheDocument();
  });

  it("agregar auto nuevo: patente obligatoria y manda solo lo cargado", async () => {
    api.addVehicle.mockResolvedValue(card());
    renderUi(<CustomerPageClient id="c1" />);
    await userEvent.click(await screen.findByRole("button", { name: "Agregar auto nuevo" }));
    const dialog = await screen.findByRole("dialog");
    await userEvent.click(within(dialog).getByRole("button", { name: "Agregar auto" }));
    expect(await within(dialog).findByText("Ingresá la patente")).toBeInTheDocument();
    expect(api.addVehicle).not.toHaveBeenCalled();
    await userEvent.type(within(dialog).getByLabelText("Patente"), "  nu123ev ");
    await userEvent.type(within(dialog).getByLabelText(/Color/), "Gris");
    await userEvent.click(within(dialog).getByRole("button", { name: "Agregar auto" }));
    // La ficha ya tiene un auto: el nuevo no es el principal.
    await waitFor(() =>
      expect(api.addVehicle).toHaveBeenCalledWith("c1", {
        plate: "nu123ev",
        is_primary: false,
        color: "Gris",
      }),
    );
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  });

  it("agregar auto nuevo: el primero de un cliente sin autos queda como principal", async () => {
    api.getCustomer.mockResolvedValue(card({ vehicles: [] }));
    api.addVehicle.mockResolvedValue(card());
    renderUi(<CustomerPageClient id="c1" />);
    await userEvent.click(await screen.findByRole("button", { name: "Agregar auto nuevo" }));
    const dialog = await screen.findByRole("dialog");
    await userEvent.type(within(dialog).getByLabelText("Patente"), "AB123CD");
    await userEvent.click(within(dialog).getByRole("button", { name: "Agregar auto" }));
    await waitFor(() =>
      expect(api.addVehicle).toHaveBeenCalledWith("c1", { plate: "AB123CD", is_primary: true }),
    );
  });

  it("agregar auto nuevo: una patente ya cargada manda a vincularla y no cierra", async () => {
    api.addVehicle.mockRejectedValue(apiError(409, "PLATE_TAKEN"));
    renderUi(<CustomerPageClient id="c1" />);
    await userEvent.click(await screen.findByRole("button", { name: "Agregar auto nuevo" }));
    const dialog = await screen.findByRole("dialog");
    await userEvent.type(within(dialog).getByLabelText("Patente"), "AB123CD");
    await userEvent.click(within(dialog).getByRole("button", { name: "Agregar auto" }));
    expect(await within(dialog).findByRole("alert")).toHaveTextContent(/ya está cargada/);
    expect(screen.getByRole("dialog")).toBeInTheDocument();
  });

  it("sin CLIENTES_EDITAR no hay acciones de escritura", async () => {
    as(staff, ["CLIENTES_VER"]);
    renderUi(<CustomerPageClient id="c1" />);
    await screen.findByRole("heading", { name: "Ana Pérez" });
    for (const name of [
      /Editar/,
      /Vincular auto/,
      /Agregar auto nuevo/,
      /Corregir/,
      /Desvincular/,
    ]) {
      expect(screen.queryByRole("button", { name })).toBeNull();
    }
  });

  it("editar: manda solo lo que cambió; PHONE_TAKEN va al campo", async () => {
    api.updateCustomer
      .mockRejectedValueOnce(apiError(409, "PHONE_TAKEN"))
      .mockResolvedValueOnce(card());
    renderUi(<CustomerPageClient id="c1" />);
    await userEvent.click(await screen.findByRole("button", { name: /Editar/ }));
    const dialog = await screen.findByRole("dialog");
    const phone = within(dialog).getByLabelText("Teléfono");
    expect(phone).toHaveValue("+54 9 11 4444-5555");
    await userEvent.clear(phone);
    await userEvent.type(phone, "1155556666");
    await userEvent.click(within(dialog).getByRole("button", { name: "Guardar cambios" }));
    expect(
      await within(dialog).findByText(/no se fusionan: corregí|Los clientes no se fusionan/),
    ).toBeInTheDocument();
    expect(api.updateCustomer).toHaveBeenCalledWith("c1", { phone: "1155556666" });
    await userEvent.click(within(dialog).getByRole("button", { name: "Guardar cambios" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  });

  it("editar: vaciar el email lo limpia con null", async () => {
    api.updateCustomer.mockResolvedValue(card());
    renderUi(<CustomerPageClient id="c1" />);
    await userEvent.click(await screen.findByRole("button", { name: /Editar/ }));
    const dialog = await screen.findByRole("dialog");
    await userEvent.clear(within(dialog).getByLabelText(/Email/));
    await userEvent.click(within(dialog).getByRole("button", { name: "Guardar cambios" }));
    await waitFor(() => expect(api.updateCustomer).toHaveBeenCalledWith("c1", { email: null }));
  });

  it("corregir patente: PLATE_TAKEN se explica; el éxito manda solo la patente", async () => {
    api.updateVehicle
      .mockRejectedValueOnce(apiError(409, "PLATE_TAKEN"))
      .mockResolvedValueOnce({} as never);
    renderUi(<CustomerPageClient id="c1" />);
    await userEvent.click(await screen.findByRole("button", { name: "Corregir AB123CD" }));
    const dialog = await screen.findByRole("dialog");
    const plate = within(dialog).getByLabelText("Patente");
    await userEvent.clear(plate);
    await userEvent.type(plate, "ZZ111AA");
    await userEvent.click(within(dialog).getByRole("button", { name: "Guardar cambios" }));
    expect(await within(dialog).findByText(/Esa patente ya es de otro auto/)).toBeInTheDocument();
    expect(api.updateVehicle).toHaveBeenCalledWith("v1", { plate: "ZZ111AA" });
    await userEvent.click(within(dialog).getByRole("button", { name: "Guardar cambios" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  });

  it("vincular auto: busca por patente y vincula (no principal si ya tiene uno)", async () => {
    api.lookupVehicle.mockResolvedValue({
      vehicle: { ...vehicle({ id: "v7", plate: "KK555LL" }) },
      customers: [{ id: "c2", name: "Carla Ruiz", phone_e164: "+5491166667777" }],
      last_job: null,
    });
    api.linkVehicle.mockResolvedValue(card());
    renderUi(<CustomerPageClient id="c1" />);
    await userEvent.click(await screen.findByRole("button", { name: /Vincular auto/ }));
    const dialog = await screen.findByRole("dialog");
    await userEvent.type(within(dialog).getByLabelText("Patente"), "kk555ll");
    await userEvent.click(within(dialog).getByRole("button", { name: "Buscar" }));
    expect(await within(dialog).findByText("KK555LL")).toBeInTheDocument();
    expect(within(dialog).getByText(/Ya está vinculado a: Carla Ruiz/)).toBeInTheDocument();
    expect(api.lookupVehicle).toHaveBeenCalledWith("kk555ll");
    await userEvent.click(within(dialog).getByRole("checkbox", { name: "Es el auto principal" }));
    await userEvent.click(within(dialog).getByRole("button", { name: "Vincular a Ana Pérez" }));
    await waitFor(() => expect(api.linkVehicle).toHaveBeenCalledWith("c1", "v7", true));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  });

  it("vincular auto: una patente que no existe avisa y no vincula", async () => {
    api.lookupVehicle.mockRejectedValue(apiError(404, "NOT_FOUND"));
    renderUi(<CustomerPageClient id="c1" />);
    await userEvent.click(await screen.findByRole("button", { name: /Vincular auto/ }));
    const dialog = await screen.findByRole("dialog");
    await userEvent.type(within(dialog).getByLabelText("Patente"), "NN000NN");
    await userEvent.click(within(dialog).getByRole("button", { name: "Buscar" }));
    expect(await within(dialog).findByRole("alert")).toHaveTextContent("No hay ningún auto");
    expect(api.linkVehicle).not.toHaveBeenCalled();
  });

  it("vincular auto: uno ya vinculado a este cliente no se ofrece de nuevo", async () => {
    api.lookupVehicle.mockResolvedValue({
      vehicle: vehicle(),
      customers: [{ id: "c1", name: "Ana Pérez", phone_e164: null }],
      last_job: null,
    });
    renderUi(<CustomerPageClient id="c1" />);
    await userEvent.click(await screen.findByRole("button", { name: /Vincular auto/ }));
    const dialog = await screen.findByRole("dialog");
    await userEvent.type(within(dialog).getByLabelText("Patente"), "AB123CD");
    await userEvent.click(within(dialog).getByRole("button", { name: "Buscar" }));
    expect(await within(dialog).findByText(/ya está vinculado a Ana Pérez/)).toBeInTheDocument();
    expect(within(dialog).queryByRole("button", { name: /Vincular a/ })).toBeNull();
  });

  it("marcar principal y desvincular", async () => {
    api.getCustomer.mockResolvedValue(
      card({ vehicles: [vehicle(), vehicle({ id: "v2", plate: "XY987ZT", is_primary: false })] }),
    );
    api.linkVehicle.mockResolvedValue(card());
    api.unlinkVehicle.mockResolvedValue();
    renderUi(<CustomerPageClient id="c1" />);
    await userEvent.click(
      await screen.findByRole("button", { name: "Marcar XY987ZT como principal" }),
    );
    await waitFor(() => expect(api.linkVehicle).toHaveBeenCalledWith("c1", "v2", true));
    await userEvent.click(screen.getByRole("button", { name: "Desvincular XY987ZT" }));
    const confirm = await screen.findByRole("dialog");
    await userEvent.click(within(confirm).getByRole("button", { name: "Desvincular" }));
    await waitFor(() => expect(api.unlinkVehicle).toHaveBeenCalledWith("c1", "v2"));
  });

  it("cumple el piso táctil de 44 px", async () => {
    renderUi(<CustomerPageClient id="c1" />);
    await screen.findByLabelText("Historial de trabajos");
    expectBig();
  });
});

describe("formatPhone", () => {
  it("formatea móviles argentinos y deja pasar lo demás", () => {
    expect(formatPhone("+5491144445555")).toBe("+54 9 11 4444-5555");
    expect(formatPhone("+5493515551234")).toBe("+54 9 351 555-1234");
    expect(formatPhone("+15551234567")).toBe("+15551234567");
    expect(formatPhone(null)).toBe("");
  });
});

describe("revisión de código: arreglos", () => {
  it("csvRowCount cuenta registros y no líneas: una nota con saltos no infla el total", () => {
    const csv = 'nombre,notas\r\nAna,"linea 1\r\nlinea 2"\r\nLuis,ok\r\n';
    expect(csvRowCount(csv)).toBe(2);
  });

  it("un auto sin patente se puede corregir: el esquema admite la patente vacía", async () => {
    const { vehicleSchema, toVehiclePatch, vehicleDefaults } =
      await import("@/features/clientes/schemas");
    const before = vehicleDefaults({
      plate: null,
      brand_model: null,
      color: null,
    } as unknown as CustomerVehicle);
    const next = { ...before, color: "Rojo" };
    expect(() => vehicleSchema.parse(next)).not.toThrow();
    expect(toVehiclePatch(next, before)).toEqual({ color: "Rojo" });
  });
});
