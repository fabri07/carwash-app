/**
 * 7.3 — Pantalla /caja: resumen del día, debe (mostrador y mora), bolsa, libro con filtros en la URL,
 * CSV con aviso de recorte, deudas y cierres con arqueo (FASE-7-CONTRATO §3.2, §5, §6).
 */
import { render, screen, waitFor, within } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import userEvent from "@testing-library/user-event";
import {
  AxiosError,
  AxiosHeaders,
  type AxiosResponse,
  type InternalAxiosRequestConfig,
} from "axios";

import { CajaPageClient } from "@/features/caja/CajaPageClient";
import * as cajaService from "@/features/caja/service";
import type { CashDay, Debt, Movement, TipsBag } from "@/features/caja/types";
import { addDays, todayInZone } from "@/lib/period";
import { getSettings, paymentMethodsApi } from "@/services/config.service";
import { useAuthStore } from "@/stores/authStore";
import { useOfflineQueueStore } from "@/stores/offlineQueueStore";
import type { PaymentMethod, PermissionCode } from "@/types/api";

const replace = jest.fn();
jest.mock("next/navigation", () => ({
  useRouter: () => ({ push: jest.fn(), replace }),
  useSearchParams: () => new URLSearchParams(),
}));
jest.mock("@/features/caja/service");
jest.mock("@/features/operacion/service");
jest.mock("@/services/catalog.service", () => ({ servicesApi: { list: jest.fn() } }));
jest.mock("@/services/config.service", () => ({
  getSettings: jest.fn(),
  resourcesApi: { list: jest.fn() },
  paymentMethodsApi: { list: jest.fn() },
  vehicleSizesApi: { list: jest.fn() },
}));

jest.setTimeout(30_000);

const TZ = "America/Argentina/Cordoba";
const axiosConfig = { headers: new AxiosHeaders() } as InternalAxiosRequestConfig;
function apiError(status: number, code: string) {
  const response = {
    status,
    data: { detail: { code, message: "x" } },
    statusText: "",
    headers: {},
    config: axiosConfig,
  } as AxiosResponse;
  return new AxiosError("x", "ERR_BAD_REQUEST", axiosConfig, null, response);
}

const stamp = {
  tenant_id: "t1",
  created_at: "2026-11-05T00:00:00Z",
  updated_at: "2026-11-05T00:00:00Z",
};
const method = (id: string, code: string, label: string): PaymentMethod =>
  ({
    id,
    code,
    label,
    for_income: true,
    for_expense: true,
    commission_bps: 0,
    settlement_account: null,
    ...stamp,
  }) as PaymentMethod;

const owner = {
  id: "u1",
  email: "dueno@example.com",
  username: null,
  role: "OWNER" as const,
  tenant_id: "t1",
  permission_profile_id: null,
};
function as(permissions: PermissionCode[]) {
  useAuthStore.setState({
    user: { ...owner, id: "u2", role: "STAFF" },
    permissions,
    permissionsLoaded: true,
  });
}

function renderUi(ui: React.ReactElement) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={qc}>{ui}</QueryClientProvider>);
}

const cash = cajaService as jest.Mocked<typeof cajaService>;

const efectivoRow = {
  payment_method_id: "m1",
  code: "EFECTIVO",
  label: "Efectivo",
  entries_cents: 3_000_000,
  exits_cents: 100_000,
  refunds_cents: 0,
  net_cents: 2_900_000,
  commission_cents: 0,
  net_after_commission_cents: 2_900_000,
  closing: null,
};
const transferenciaRow = {
  payment_method_id: "m3",
  code: "TRANSFERENCIA",
  label: "Transferencia",
  entries_cents: 550_000,
  exits_cents: 0,
  refunds_cents: 0,
  net_cents: 550_000,
  commission_cents: 11_000,
  net_after_commission_cents: 539_000,
  closing: null,
};
function cashDay(over: Partial<CashDay> = {}): CashDay {
  return {
    date: todayInZone(new Date(), TZ),
    timezone: TZ,
    invoiced_cents: 4_000_000,
    invoiced_jobs: 2,
    collected_cents: 3_450_000,
    tips_cents: 100_000,
    commissions_cents: 11_000,
    cash_cents: 3_450_000,
    net_cents: 3_439_000,
    refund_commission_cents: 0,
    pending_cents: 600_000,
    pending_generated_cents: 600_000,
    debtors: 1,
    arrears_cents: 250_000,
    arrears_debtors: 3,
    uses_closings: false,
    methods: [efectivoRow, transferenciaRow],
    ...over,
  } as CashDay;
}
const movement = (over: Partial<Movement> = {}): Movement =>
  ({
    id: "mv1",
    amount_cents: 2_000_000,
    commission_cents: 0,
    direction: "ENTRADA",
    job_id: "j1",
    kind: "COBRO",
    notes: null,
    occurred_at: "2026-11-30T15:00:00Z",
    payment_id: "p1",
    payment_kind: "SALDO",
    payment_method_id: "m1",
    payment_method_label: "Efectivo",
    ...over,
  }) as Movement;
const page = <T,>(items: T[]) => ({
  items,
  total: items.length,
  limit: 25,
  offset: 0,
  has_more: false,
});
const tipsBag = (over: Partial<TipsBag> = {}): TipsBag =>
  ({
    date_from: "2026-11-30",
    date_to: "2026-11-30",
    gross_cents: 100_000,
    commission_cents: 2_000,
    net_cents: 98_000,
    distributed_cents: 30_000,
    undistributed_cents: 68_000,
    truncated: false,
    by_method: [
      {
        payment_method_id: "m3",
        label: "Transferencia",
        gross_cents: 100_000,
        commission_cents: 2_000,
        net_cents: 98_000,
      },
    ],
    lines: [
      {
        payment_id: "t1",
        job_id: "j1",
        occurred_at: "2026-11-30T16:00:00Z",
        payment_method_id: "m3",
        payment_method_label: "Transferencia",
        amount_cents: 100_000,
        commission_cents: 2_000,
        plate_masked: "***0ZZ",
      },
    ],
    ...over,
  }) as TipsBag;
const debt = (over: Partial<Debt> = {}): Debt =>
  ({
    job_id: "j9",
    customer_id: "c9",
    customer_name: "Cliente Moroso",
    vehicle_plate: "ZZ999ZZ",
    status: "RETIRADO",
    finished_at: "2026-11-20T15:00:00Z",
    total_cents: 2_000_000,
    paid_cents: 500_000,
    balance_cents: 1_500_000,
    ...over,
  }) as Debt;

beforeEach(() => {
  jest.clearAllMocks();
  useOfflineQueueStore.setState({ items: [], failed: [] });
  useAuthStore.setState({ user: owner, permissions: [], permissionsLoaded: true });
  (getSettings as jest.Mock).mockResolvedValue({ timezone: TZ });
  (paymentMethodsApi.list as jest.Mock).mockResolvedValue(
    page([method("m1", "EFECTIVO", "Efectivo"), method("m3", "TRANSFERENCIA", "Transferencia")]),
  );
  cash.getCashDay.mockResolvedValue(cashDay());
  cash.listMovements.mockResolvedValue(
    page([
      movement(),
      movement({
        id: "mv2",
        direction: "SALIDA",
        kind: "DEVOLUCION",
        amount_cents: 100_000,
        payment_kind: "DEVOLUCION",
        job_id: null,
      }),
    ]) as never,
  );
  cash.getTips.mockResolvedValue(tipsBag());
  cash.listDebts.mockResolvedValue(
    page([
      debt(),
      debt({ job_id: "j8", status: "FINALIZADO", customer_name: "Cliente Mostrador" }),
    ]) as never,
  );
});

describe("Resumen del día", () => {
  it("muestra facturado, cobrado, propinas y la caja por medio, en pesos con formato argentino", async () => {
    renderUi(<CajaPageClient />);
    const resumen = await screen.findByRole("region", { name: "Resumen del día" });
    const top = resumen.querySelector("dl") as HTMLElement;
    const stat = (label: string) => within(top).getByText(label).closest("div")!;
    expect(stat("Facturado")).toHaveTextContent("$ 40.000,00");
    expect(stat("Cobrado")).toHaveTextContent("$ 34.500,00");
    expect(stat("Cobrado")).toHaveTextContent("Sin propinas");
    expect(stat("Propinas")).toHaveTextContent("$ 1.000,00");
    expect(stat("Comisiones")).toHaveTextContent("$ 110,00");
    const methods = within(resumen).getAllByRole("listitem");
    expect(methods[0]).toHaveTextContent("Efectivo");
    expect(methods[0]).toHaveTextContent("$ 29.000,00"); // neto de caja
    expect(methods[1]).toHaveTextContent("Transferencia");
    expect(methods[1]).toHaveTextContent("$ 5.390,00"); // neto menos comisión
  });

  it("separa el debe en mostrador y mora, sin sumarlos", async () => {
    renderUi(<CajaPageClient />);
    const resumen = await screen.findByRole("region", { name: "Resumen del día" });
    const mostrador = within(resumen).getByText("En el mostrador").closest("div")!;
    const mora = within(resumen).getByText("Mora").closest("div")!;
    expect(mostrador).toHaveTextContent("$ 6.000,00");
    expect(mostrador).toHaveTextContent("1 cliente todavía en el local");
    expect(mora).toHaveTextContent("$ 2.500,00");
    expect(mora).toHaveTextContent("3 clientes que ya se fueron debiendo");
    expect(within(resumen).queryByText("$ 8.500,00")).not.toBeInTheDocument();
  });

  it("un día sin movimientos muestra ceros, no errores", async () => {
    cash.getCashDay.mockResolvedValue(
      cashDay({
        invoiced_cents: 0,
        invoiced_jobs: 0,
        collected_cents: 0,
        tips_cents: 0,
        commissions_cents: 0,
        cash_cents: 0,
        net_cents: 0,
        pending_cents: 0,
        debtors: 0,
        arrears_cents: 0,
        arrears_debtors: 0,
        methods: [],
      }),
    );
    renderUi(<CajaPageClient />);
    expect(await screen.findByText("No hay movimientos este día.")).toBeInTheDocument();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  it("pide el día de HOY del negocio y el selector cambia de día y lo escribe en la URL", async () => {
    renderUi(<CajaPageClient />);
    await screen.findByRole("region", { name: "Resumen del día" });
    const hoy = todayInZone(new Date(), TZ);
    expect(cash.getCashDay).toHaveBeenCalledWith(hoy);
    await userEvent.click(screen.getByRole("button", { name: "Ayer" }));
    const ayer = addDays(hoy, -1);
    await waitFor(() => expect(cash.getCashDay).toHaveBeenCalledWith(ayer));
    expect(replace).toHaveBeenLastCalledWith(`/caja?date=${ayer}`, { scroll: false });
    await userEvent.click(screen.getByRole("button", { name: "Hoy" }));
    expect(replace).toHaveBeenLastCalledWith("/caja", { scroll: false });
  });

  it("arranca en la fecha de la URL", async () => {
    renderUi(<CajaPageClient search={{ date: "2026-11-15" }} />);
    await waitFor(() => expect(cash.getCashDay).toHaveBeenCalledWith("2026-11-15"));
    expect(screen.getByLabelText("Ir a un día")).toHaveValue("2026-11-15");
  });

  it("un fallo del servidor se avisa en castellano", async () => {
    cash.getCashDay.mockRejectedValue(apiError(500, "INTERNAL_ERROR"));
    renderUi(<CajaPageClient />);
    expect(await screen.findByText(/El servidor no pudo procesar el pedido/)).toBeInTheDocument();
  });
});

describe("Permisos", () => {
  it("sin CAJA_VER no se ve la caja", async () => {
    as(["AGENDA_VER"]);
    renderUi(<CajaPageClient />);
    expect(await screen.findByText(/No tenés acceso a la caja/)).toBeInTheDocument();
    expect(cash.getCashDay).not.toHaveBeenCalled();
  });

  it("con CAJA_VER pero sin COBROS_REGISTRAR no hay botón de cerrar caja; el resto se ve", async () => {
    as(["CAJA_VER"]);
    renderUi(<CajaPageClient />);
    await screen.findByRole("region", { name: "Resumen del día" });
    expect(screen.queryByRole("button", { name: /Cerrar caja de/ })).not.toBeInTheDocument();
    expect(screen.getByRole("region", { name: "Libro de movimientos" })).toBeInTheDocument();
    expect(await screen.findAllByText("Ver")).not.toHaveLength(0); // deudas: solo ver, no cobrar
  });
});

describe("Bolsa de propinas y deudas", () => {
  it("muestra el total, el neto por medio y la patente enmascarada", async () => {
    renderUi(<CajaPageClient />);
    const bolsa = await screen.findByRole("region", { name: "Bolsa de propinas" });
    await within(bolsa).findByText(/\*\*\*0ZZ/);
    expect(within(bolsa).getByText("Neto a repartir").closest("div")).toHaveTextContent("$ 980,00");
    expect(within(bolsa).getByText(/− comisión \$ 20,00 = \$ 980,00/)).toBeInTheDocument();
  });

  it("lista las deudas diciendo si están en el mostrador o ya son mora, con enlace para cobrar", async () => {
    renderUi(<CajaPageClient />);
    const deudas = await screen.findByRole("region", { name: "Deudas" });
    const moroso = (await within(deudas).findByText("Cliente Moroso")).closest("tr")!;
    expect(moroso).toHaveTextContent("Mora");
    expect(moroso).toHaveTextContent("$ 15.000,00");
    const mostrador = within(deudas).getByText("Cliente Mostrador").closest("tr")!;
    expect(mostrador).toHaveTextContent("Mostrador");
    expect(within(moroso).getByRole("link", { name: "Cobrar" })).toHaveAttribute(
      "href",
      "/operacion/j9",
    );
  });
});

describe("Libro de movimientos", () => {
  it("muestra las salidas en negativo y sigue al día elegido", async () => {
    renderUi(<CajaPageClient search={{ date: "2026-11-30" }} />);
    const libro = await screen.findByRole("region", { name: "Libro de movimientos" });
    await within(libro).findByText("Devolución");
    const rows = within(libro).getAllByRole("row");
    expect(rows[1]).toHaveTextContent("$ 20.000,00");
    expect(rows[2]).toHaveTextContent("-$ 1.000,00");
    expect(cash.listMovements).toHaveBeenCalledWith(
      { from: "2026-11-30", to: "2026-11-30" },
      { limit: 25, offset: 0 },
    );
  });

  it("los filtros viajan al servidor y a la URL", async () => {
    renderUi(<CajaPageClient search={{ date: "2026-11-30" }} />);
    const libro = await screen.findByRole("region", { name: "Libro de movimientos" });
    await userEvent.selectOptions(within(libro).getByLabelText("Tipo"), "PROPINA");
    await userEvent.selectOptions(within(libro).getByLabelText("Medio"), "m3");
    await waitFor(() =>
      expect(cash.listMovements).toHaveBeenLastCalledWith(
        { from: "2026-11-30", to: "2026-11-30", payment_method_id: "m3", kind: "PROPINA" },
        { limit: 25, offset: 0 },
      ),
    );
    expect(replace).toHaveBeenLastCalledWith("/caja?date=2026-11-30&medio=m3&tipo=PROPINA", {
      scroll: false,
    });
  });

  it("arranca con los filtros de la URL", async () => {
    renderUi(
      <CajaPageClient
        search={{
          date: "2026-11-30",
          desde: "2026-11-01",
          hasta: "2026-11-30",
          tipo: "COBRO",
          medio: "0b5c2f6e-1d3a-4c7e-9a10-2f4e6d8c0a11",
          filas: "50",
          pagina: "50",
        }}
      />,
    );
    await waitFor(() =>
      expect(cash.listMovements).toHaveBeenCalledWith(
        {
          from: "2026-11-01",
          to: "2026-11-30",
          payment_method_id: "0b5c2f6e-1d3a-4c7e-9a10-2f4e6d8c0a11",
          kind: "COBRO",
        },
        { limit: 50, offset: 50 },
      ),
    );
  });

  it("un medio inválido o repetido en la URL se ignora en vez de pedirle un 422 al servidor", async () => {
    renderUi(
      <CajaPageClient
        search={{ date: "2026-11-30", medio: ["abc", "def"], desde: "2026-11-30" }}
      />,
    );
    await waitFor(() => expect(cash.listMovements).toHaveBeenCalled());
    const filters = (cash.listMovements as jest.Mock).mock.calls[0][0];
    expect(filters).not.toHaveProperty("payment_method_id");
  });

  it("un rango de más de 93 días se rechaza sin pedirlo al servidor", async () => {
    renderUi(
      <CajaPageClient search={{ date: "2026-11-30", desde: "2026-01-01", hasta: "2026-11-30" }} />,
    );
    const libro = await screen.findByRole("region", { name: "Libro de movimientos" });
    expect(await within(libro).findByRole("alert")).toHaveTextContent(/hasta 93 días/);
    expect(cash.listMovements).not.toHaveBeenCalled();
    expect(cash.getTips).not.toHaveBeenCalled();
  });

  describe("CSV", () => {
    beforeEach(() => {
      URL.createObjectURL = jest.fn(() => "blob:x");
      URL.revokeObjectURL = jest.fn();
      jest.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => undefined);
    });
    afterEach(() => jest.restoreAllMocks());

    it("baja todo el filtro y confirma", async () => {
      cash.exportMovementsCsv.mockResolvedValue({ blob: new Blob(["x"]), truncated: false });
      renderUi(<CajaPageClient search={{ date: "2026-11-30" }} />);
      await userEvent.click(await screen.findByRole("button", { name: /Descargar CSV/ }));
      await waitFor(() =>
        expect(cash.exportMovementsCsv).toHaveBeenCalledWith({
          from: "2026-11-30",
          to: "2026-11-30",
        }),
      );
      expect(await screen.findByText(/todos los movimientos del filtro/)).toBeInTheDocument();
    });

    it("avisa si el servidor lo recortó (X-Truncated)", async () => {
      cash.exportMovementsCsv.mockResolvedValue({ blob: new Blob(["x"]), truncated: true });
      renderUi(<CajaPageClient search={{ date: "2026-11-30" }} />);
      await userEvent.click(await screen.findByRole("button", { name: /Descargar CSV/ }));
      expect(await screen.findByText(/quedó incompleto/)).toBeInTheDocument();
    });

    it("un error de red se avisa y no pasa por completo", async () => {
      cash.exportMovementsCsv.mockRejectedValue(apiError(500, "INTERNAL_ERROR"));
      renderUi(<CajaPageClient search={{ date: "2026-11-30" }} />);
      await userEvent.click(await screen.findByRole("button", { name: /Descargar CSV/ }));
      expect(
        await screen.findByText("No se pudo descargar el CSV. Probá de nuevo."),
      ).toBeInTheDocument();
    });
  });
});

describe("Cierre de caja", () => {
  const closing = {
    id: "cl1",
    business_date: "2026-11-30",
    payment_method_id: "m1",
    opening_cents: 500_000,
    expected_cents: 3_400_000,
    counted_cents: 3_350_000,
    difference_cents: -50_000,
    notes: "Faltó un billete",
    voided: false,
  };

  async function openDialog() {
    renderUi(<CajaPageClient search={{ date: "2026-11-30" }} />);
    await userEvent.click(await screen.findByRole("button", { name: "Cerrar caja de Efectivo" }));
    return screen.getByRole("dialog");
  }

  it("carga apertura y contado con el parser es-AR y manda centavos enteros con su Idempotency-Key", async () => {
    cash.closeCash.mockResolvedValue({ ...closing } as never);
    const dialog = await openDialog();
    await userEvent.clear(within(dialog).getByLabelText("Había al abrir"));
    await userEvent.type(within(dialog).getByLabelText("Había al abrir"), "5.000");
    await userEvent.type(within(dialog).getByLabelText("Contado ahora"), "33.500,50");
    // Con 29.000 de neto y 5.000 de apertura se espera 34.000 (solo una estimación).
    expect(within(dialog).getByText(/se espera \$ 34\.000,00/)).toBeInTheDocument();
    await userEvent.click(within(dialog).getByRole("button", { name: "Cerrar caja" }));
    await waitFor(() => expect(cash.closeCash).toHaveBeenCalledTimes(1));
    const [body, key] = cash.closeCash.mock.calls[0]!;
    expect(body).toEqual({
      business_date: "2026-11-30",
      payment_method_id: "m1",
      opening_cents: 500_000,
      counted_cents: 3_350_050,
    });
    expect(typeof key).toBe("string");
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
  });

  it("no deja cerrar con un contado ilegible o vacío", async () => {
    const dialog = await openDialog();
    const cerrar = within(dialog).getByRole("button", { name: "Cerrar caja" });
    expect(cerrar).toBeDisabled();
    await userEvent.type(within(dialog).getByLabelText("Contado ahora"), "20.5");
    expect(cerrar).toBeDisabled();
    expect(cash.closeCash).not.toHaveBeenCalled();
  });

  it("un reintento con el mismo cuerpo reusa la clave; con otro cuerpo, una nueva", async () => {
    cash.closeCash.mockRejectedValue(apiError(500, "INTERNAL_ERROR"));
    const dialog = await openDialog();
    await userEvent.type(within(dialog).getByLabelText("Contado ahora"), "100");
    await userEvent.click(within(dialog).getByRole("button", { name: "Cerrar caja" }));
    await waitFor(() => expect(cash.closeCash).toHaveBeenCalledTimes(1));
    await within(dialog).findByRole("alert");
    await userEvent.click(within(dialog).getByRole("button", { name: "Cerrar caja" }));
    await waitFor(() => expect(cash.closeCash).toHaveBeenCalledTimes(2));
    expect(cash.closeCash.mock.calls[1]![1]).toBe(cash.closeCash.mock.calls[0]![1]);
    await userEvent.clear(within(dialog).getByLabelText("Contado ahora"));
    await userEvent.type(within(dialog).getByLabelText("Contado ahora"), "200");
    await userEvent.click(within(dialog).getByRole("button", { name: "Cerrar caja" }));
    await waitFor(() => expect(cash.closeCash).toHaveBeenCalledTimes(3));
    expect(cash.closeCash.mock.calls[2]![1]).not.toBe(cash.closeCash.mock.calls[0]![1]);
  });

  it("un 409 CLOSING_EXISTS se explica y el diálogo no se cierra", async () => {
    cash.closeCash.mockRejectedValue(apiError(409, "CLOSING_EXISTS"));
    const dialog = await openDialog();
    await userEvent.type(within(dialog).getByLabelText("Contado ahora"), "100");
    await userEvent.click(within(dialog).getByRole("button", { name: "Cerrar caja" }));
    expect(await within(dialog).findByRole("alert")).toHaveTextContent(/Ya hay un cierre/);
    expect(screen.getByRole("dialog")).toBeInTheDocument();
  });

  it("muestra el arqueo: esperado, contado y la diferencia como faltante, sin corregirla", async () => {
    cash.getCashDay.mockResolvedValue(
      cashDay({ uses_closings: true, methods: [{ ...efectivoRow, closing }, transferenciaRow] }),
    );
    renderUi(<CajaPageClient search={{ date: "2026-11-30" }} />);
    const resumen = await screen.findByRole("region", { name: "Resumen del día" });
    const cards = within(resumen).getAllByRole("listitem");
    expect(cards[0]).toHaveTextContent("Caja cerrada");
    expect(cards[0]).toHaveTextContent("$ 34.000,00"); // esperado al cerrar
    expect(cards[0]).toHaveTextContent("$ 33.500,00"); // contado
    expect(cards[0]).toHaveTextContent("Faltante $ 500,00");
    expect(cards[0]).toHaveTextContent("Faltó un billete");
    // La otra caja, sin cerrar, avisa porque el negocio ya usa los cierres.
    expect(cards[1]).toHaveTextContent("Sin cerrar");
    expect(
      within(cards[0]!).queryByRole("button", { name: /Cerrar caja de/ }),
    ).not.toBeInTheDocument();
  });

  it("los egresos son «Salidas», no plata devuelta; las devoluciones van aparte", async () => {
    cash.getCashDay.mockResolvedValue(
      cashDay({ methods: [efectivoRow, { ...transferenciaRow, refunds_cents: 25_000 }] }),
    );
    renderUi(<CajaPageClient search={{ date: "2026-11-30" }} />);
    const resumen = await screen.findByRole("region", { name: "Resumen del día" });
    const cards = within(resumen).getAllByRole("listitem");
    expect(cards[0]).toHaveTextContent("Entradas");
    expect(cards[0]).toHaveTextContent("Salidas");
    expect(cards[0]).not.toHaveTextContent(/devol|devuel/i);
    expect(cards[1]).toHaveTextContent("Devoluciones a clientes (dentro de las salidas): $ 250,00");
  });

  it("anula un cierre con motivo", async () => {
    cash.getCashDay.mockResolvedValue(
      cashDay({ uses_closings: true, methods: [{ ...efectivoRow, closing }] }),
    );
    cash.voidClosing.mockResolvedValue({ ...closing, voided: true } as never);
    renderUi(<CajaPageClient search={{ date: "2026-11-30" }} />);
    await userEvent.click(await screen.findByRole("button", { name: "Anular cierre" }));
    const dialog = screen.getByRole("dialog");
    await userEvent.type(within(dialog).getByLabelText("Motivo"), "Cargué mal el contado");
    await userEvent.click(within(dialog).getByRole("button", { name: "Anular cierre" }));
    await waitFor(() =>
      expect(cash.voidClosing).toHaveBeenCalledWith("cl1", "Cargué mal el contado"),
    );
  });

  it("un día sin cierres no avisa 'sin cerrar' si el negocio no los usa", async () => {
    renderUi(<CajaPageClient search={{ date: "2026-11-30" }} />);
    await screen.findByRole("region", { name: "Resumen del día" });
    expect(screen.queryByText("Sin cerrar")).not.toBeInTheDocument();
  });
});
