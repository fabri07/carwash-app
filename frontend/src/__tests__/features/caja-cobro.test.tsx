/**
 * 7.3 — Diálogo de cobro: propina opcional y "Cobrar y entregar" (FASE-7-CONTRATO D7-2, M1, M4, M5).
 * Toda acción va por la cola offline: el id del ítem es la Idempotency-Key, un 409 duplicado cuenta
 * como éxito y un CONFLICT no.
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

import { JobPageClient } from "@/features/operacion/JobPageClient";
import * as service from "@/features/operacion/service";
import { undersizedControls } from "@/features/operacion/touch";
import type { Job } from "@/features/operacion/types";
import { getSettings, paymentMethodsApi } from "@/services/config.service";
import { useAuthStore } from "@/stores/authStore";
import { useOfflineQueueStore } from "@/stores/offlineQueueStore";
import type { PaymentMethod, PermissionCode } from "@/types/api";

jest.mock("next/navigation", () => ({
  useRouter: () => ({ push: jest.fn(), replace: jest.fn() }),
  useSearchParams: () => new URLSearchParams(),
}));
jest.mock("@/features/operacion/service");
jest.mock("@/services/catalog.service", () => ({ servicesApi: { list: jest.fn() } }));
jest.mock("@/services/config.service", () => ({
  getSettings: jest.fn(),
  resourcesApi: { list: jest.fn() },
  paymentMethodsApi: { list: jest.fn() },
  vehicleSizesApi: { list: jest.fn() },
}));

jest.setTimeout(30_000);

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
const efectivo = method("m1", "EFECTIVO", "Efectivo");
const transferencia = method("m3", "TRANSFERENCIA", "Transferencia");

function job(over: Partial<Job> = {}): Job {
  return {
    id: "j1",
    status: "FINALIZADO",
    arrived_at: "2030-11-25T13:00:00Z",
    scheduled_at: null,
    started_at: null,
    finished_at: "2030-11-25T14:00:00Z",
    picked_up_at: null,
    settled_at: null,
    cancel_delay_from: null,
    tolerance_min: 20,
    arrival_delay_min: 0,
    entry_mode: "EN_VIVO",
    channel: "CARGA_MANUAL",
    booking_id: null,
    booking_code: null,
    resource_id: "r1",
    vehicle_size_id: "s1",
    vehicle_plate: "ZZ000ZZ",
    customer: { id: "c1", name: "Cliente Demo", phone_e164: "+5493510000001" },
    services: [
      {
        service_id: "sv1",
        name: "Lavado completo",
        duration_min: 60,
        price_cents: 2_000_000,
        pricing_mode: "PRECIO_FIJO",
      },
    ],
    base_price_cents: 2_000_000,
    discount_cents: 0,
    surcharge_cents: 0,
    total_cents: 2_000_000,
    paid_cents: 0,
    balance_due_cents: 2_000_000,
    payments: [],
    tips: [],
    inspection: null,
    notes: null,
    ...over,
  } as Job;
}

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

const sv = service as jest.Mocked<typeof service>;

beforeEach(() => {
  jest.clearAllMocks();
  useOfflineQueueStore.setState({ items: [], failed: [] });
  useAuthStore.setState({ user: owner, permissions: [], permissionsLoaded: true });
  (getSettings as jest.Mock).mockResolvedValue({ timezone: "America/Argentina/Cordoba" });
  (paymentMethodsApi.list as jest.Mock).mockResolvedValue({
    items: [efectivo, transferencia],
    total: 2,
    limit: 200,
    offset: 0,
    has_more: false,
  });
  sv.getJob.mockResolvedValue(job());
  sv.listJobEvents.mockResolvedValue({
    items: [],
    total: 0,
    limit: 20,
    offset: 0,
    has_more: false,
  } as never);
});

describe("Cobrar y entregar", () => {
  it("cobra el saldo completo y entrega en 2 toques, sin mandar importe", async () => {
    sv.chargeAndDeliver.mockResolvedValue(job({ status: "RETIRADO", balance_due_cents: 0 }));
    renderUi(<JobPageClient id="j1" />);
    await userEvent.click(await screen.findByRole("button", { name: "COBRAR Y ENTREGAR" }));
    expect(screen.getByLabelText("Medio de pago")).toHaveValue("m1");
    await userEvent.click(screen.getByRole("button", { name: /CONFIRMAR COBRAR Y ENTREGAR/ }));
    await waitFor(() => expect(sv.chargeAndDeliver).toHaveBeenCalledTimes(1));
    const [id, body, key] = sv.chargeAndDeliver.mock.calls[0]!;
    expect(id).toBe("j1");
    expect(body.payment_method_id).toBe("m1");
    expect(body).not.toHaveProperty("amount_cents"); // R-N6: el servidor cobra el saldo exacto
    expect(body).not.toHaveProperty("tip");
    expect(typeof body.occurred_at).toBe("string");
    expect(typeof key).toBe("string");
  });

  it("con propina por otro medio: la manda aparte, en centavos enteros, y el saldo no la incluye", async () => {
    sv.chargeAndDeliver.mockResolvedValue(job({ status: "RETIRADO", balance_due_cents: 0 }));
    renderUi(<JobPageClient id="j1" />);
    await userEvent.click(await screen.findByRole("button", { name: "COBRAR Y ENTREGAR" }));
    await userEvent.click(screen.getByRole("button", { name: "Agregar propina" }));
    await userEvent.selectOptions(screen.getByLabelText("Medio de la propina"), "m3");
    await userEvent.type(screen.getByLabelText("Importe de la propina"), "1.500,50");
    // El texto del panel dice el saldo del SERVICIO, no suma la propina.
    expect(screen.getByText(/Se cobra el saldo completo \(\$ 20\.000,00\)/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: /CONFIRMAR COBRAR Y ENTREGAR/ }));
    await waitFor(() => expect(sv.chargeAndDeliver).toHaveBeenCalledTimes(1));
    const body = sv.chargeAndDeliver.mock.calls[0]![1];
    expect(body.payment_method_id).toBe("m1");
    expect(body.tip).toEqual({ amount_cents: 150_050, payment_method_id: "m3" });
  });

  it("una propina encendida sin importe válido bloquea el botón (lo ambiguo se rechaza)", async () => {
    renderUi(<JobPageClient id="j1" />);
    await userEvent.click(await screen.findByRole("button", { name: "COBRAR Y ENTREGAR" }));
    await userEvent.click(screen.getByRole("button", { name: "Agregar propina" }));
    const confirm = screen.getByRole("button", { name: /CONFIRMAR COBRAR Y ENTREGAR/ });
    expect(confirm).toBeDisabled();
    await userEvent.type(screen.getByLabelText("Importe de la propina"), "20.5"); // punto que no es de miles
    expect(confirm).toBeDisabled();
    await userEvent.clear(screen.getByLabelText("Importe de la propina"));
    await userEvent.type(screen.getByLabelText("Importe de la propina"), "20.000");
    expect(confirm).toBeEnabled();
    await userEvent.click(screen.getByRole("button", { name: "Quitar la propina" }));
    expect(confirm).toBeEnabled();
  });

  it("vale desde COBRADO con saldo 0: solo entrega (y deja la propina si hay)", async () => {
    sv.getJob.mockResolvedValue(
      job({ status: "COBRADO", balance_due_cents: 0, paid_cents: 2_000_000 }),
    );
    sv.chargeAndDeliver.mockResolvedValue(job({ status: "RETIRADO", balance_due_cents: 0 }));
    renderUi(<JobPageClient id="j1" />);
    await userEvent.click(await screen.findByRole("button", { name: "COBRAR Y ENTREGAR" }));
    expect(screen.getByText(/El servicio ya está pagado/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: /CONFIRMAR COBRAR Y ENTREGAR/ }));
    await waitFor(() => expect(sv.chargeAndDeliver).toHaveBeenCalledTimes(1));
  });

  it("no se ofrece en PRESENTE, EN_PROCESO ni RETIRADO", async () => {
    for (const status of ["PRESENTE", "EN_PROCESO", "RETIRADO"] as const) {
      sv.getJob.mockResolvedValue(job({ status }));
      const { unmount } = renderUi(<JobPageClient id="j1" />);
      await screen.findByText(/Cliente Demo/);
      expect(screen.queryByRole("button", { name: "COBRAR Y ENTREGAR" })).not.toBeInTheDocument();
      unmount();
    }
  });

  it("sin COBROS_REGISTRAR no aparecen ni cobrar y entregar ni propina", async () => {
    as(["AGENDA_VER", "JOBS_OPERAR"]);
    renderUi(<JobPageClient id="j1" />);
    await screen.findByText(/Cliente Demo/);
    expect(screen.queryByRole("button", { name: "COBRAR Y ENTREGAR" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Dejar propina" })).not.toBeInTheDocument();
  });

  it("un 409 DUPLICATE_IDEMPOTENT cuenta como éxito: sin error y la cola queda vacía", async () => {
    sv.chargeAndDeliver.mockRejectedValue(apiError(409, "DUPLICATE_IDEMPOTENT"));
    renderUi(<JobPageClient id="j1" />);
    await userEvent.click(await screen.findByRole("button", { name: "COBRAR Y ENTREGAR" }));
    await userEvent.click(screen.getByRole("button", { name: /CONFIRMAR COBRAR Y ENTREGAR/ }));
    await waitFor(() => expect(sv.chargeAndDeliver).toHaveBeenCalledTimes(1));
    await waitFor(() =>
      expect(
        screen.queryByRole("button", { name: /CONFIRMAR COBRAR Y ENTREGAR/ }),
      ).not.toBeInTheDocument(),
    );
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    expect(useOfflineQueueStore.getState().items).toHaveLength(0);
    expect(useOfflineQueueStore.getState().failed).toHaveLength(0);
  });

  it("un 409 CONFLICT NO cuenta como éxito: avisa, no cierra y no queda en la cola", async () => {
    sv.chargeAndDeliver.mockRejectedValue(apiError(409, "CONFLICT"));
    renderUi(<JobPageClient id="j1" />);
    await userEvent.click(await screen.findByRole("button", { name: "COBRAR Y ENTREGAR" }));
    await userEvent.click(screen.getByRole("button", { name: /CONFIRMAR COBRAR Y ENTREGAR/ }));
    expect(await screen.findByRole("alert")).toHaveTextContent(/ya se había registrado/);
    expect(screen.getByRole("button", { name: /CONFIRMAR COBRAR Y ENTREGAR/ })).toBeInTheDocument();
    expect(useOfflineQueueStore.getState().items).toHaveLength(0);
  });

  it("sin señal queda en la cola y el id del ítem ES la Idempotency-Key (con la hora del toque)", async () => {
    sv.chargeAndDeliver.mockRejectedValue(
      new AxiosError("Network Error", "ERR_NETWORK", axiosConfig),
    );
    renderUi(<JobPageClient id="j1" />);
    await userEvent.click(await screen.findByRole("button", { name: "COBRAR Y ENTREGAR" }));
    await userEvent.click(screen.getByRole("button", { name: /CONFIRMAR COBRAR Y ENTREGAR/ }));
    await waitFor(() => expect(useOfflineQueueStore.getState().items).toHaveLength(1));
    const item = useOfflineQueueStore.getState().items[0]!;
    expect(item.kind).toBe("operacion.charge-deliver");
    expect(sv.chargeAndDeliver.mock.calls[0]![2]).toBe(item.id);
    // Al volver la señal se reenvía con la MISMA clave y la misma hora de toque.
    sv.chargeAndDeliver.mockResolvedValue(job({ status: "RETIRADO", balance_due_cents: 0 }));
    window.dispatchEvent(new Event("online"));
    await waitFor(() => expect(sv.chargeAndDeliver).toHaveBeenCalledTimes(2));
    expect(sv.chargeAndDeliver.mock.calls[1]![2]).toBe(item.id);
    expect(sv.chargeAndDeliver.mock.calls[1]![1].occurred_at).toBe(
      sv.chargeAndDeliver.mock.calls[0]![1].occurred_at,
    );
  });

  it("el panel cumple el piso táctil de 44 px", async () => {
    renderUi(<JobPageClient id="j1" />);
    await userEvent.click(await screen.findByRole("button", { name: "COBRAR Y ENTREGAR" }));
    await userEvent.click(screen.getByRole("button", { name: "Agregar propina" }));
    expect(undersizedControls(document.body).map((e) => e.outerHTML.slice(0, 120))).toEqual([]);
  });
});

describe("Propina", () => {
  it("se deja después de cobrar: POST de la propina con su medio, sin tocar el saldo", async () => {
    sv.getJob.mockResolvedValue(
      job({ status: "COBRADO", balance_due_cents: 0, paid_cents: 2_000_000 }),
    );
    sv.recordTip.mockResolvedValue(job({ status: "COBRADO", balance_due_cents: 0 }));
    renderUi(<JobPageClient id="j1" />);
    await userEvent.click(await screen.findByRole("button", { name: "Dejar propina" }));
    await userEvent.selectOptions(screen.getByLabelText("Medio de la propina"), "m3");
    await userEvent.type(screen.getByLabelText("Importe de la propina"), "500");
    await userEvent.click(screen.getByRole("button", { name: /CONFIRMAR PROPINA/ }));
    await waitFor(() => expect(sv.recordTip).toHaveBeenCalledTimes(1));
    const [id, body, key] = sv.recordTip.mock.calls[0]!;
    expect(id).toBe("j1");
    expect(body).toMatchObject({ amount_cents: 50_000, payment_method_id: "m3" });
    expect(typeof body.occurred_at).toBe("string");
    expect(typeof key).toBe("string");
  });

  it("un 409 duplicado de la propina es éxito", async () => {
    sv.getJob.mockResolvedValue(job({ status: "RETIRADO", balance_due_cents: 0 }));
    sv.recordTip.mockRejectedValue(apiError(409, "DUPLICATE_IDEMPOTENT"));
    renderUi(<JobPageClient id="j1" />);
    await userEvent.click(await screen.findByRole("button", { name: "Dejar propina" }));
    await userEvent.type(screen.getByLabelText("Importe de la propina"), "500");
    await userEvent.click(screen.getByRole("button", { name: /CONFIRMAR PROPINA/ }));
    await waitFor(() => expect(sv.recordTip).toHaveBeenCalledTimes(1));
    await waitFor(() =>
      expect(screen.queryByRole("button", { name: /CONFIRMAR PROPINA/ })).not.toBeInTheDocument(),
    );
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    expect(useOfflineQueueStore.getState().failed).toHaveLength(0);
  });

  it("las propinas se listan aparte: no cambian el total ni el saldo del servicio", async () => {
    sv.getJob.mockResolvedValue(
      job({
        status: "RETIRADO",
        balance_due_cents: 0,
        paid_cents: 2_000_000,
        tips: [
          {
            id: "p1",
            kind: "PROPINA",
            amount_cents: 50_000,
            occurred_at: "2030-11-25T15:00:00Z",
            payment_method_id: "m3",
            voided: false,
          },
          {
            id: "p2",
            kind: "PROPINA",
            amount_cents: 10_000,
            occurred_at: "2030-11-25T15:01:00Z",
            payment_method_id: "m1",
            voided: true,
          },
        ],
      }),
    );
    renderUi(<JobPageClient id="j1" />);
    const section = await screen.findByRole("region", { name: "Propinas" });
    expect(within(section).getByText(/Propina \$ 500,00/)).toBeInTheDocument();
    expect(within(section).getByText("Anulada")).toBeInTheDocument();
    expect(screen.getByText(/Total \$ 20\.000,00/)).toBeInTheDocument();
    expect(screen.getByText("Pagado")).toBeInTheDocument();
    // Cobros: la propina no está en la lista de cobros del servicio.
    expect(screen.getByText("Todavía no hay cobros.")).toBeInTheDocument();
  });

  it("anular una propina pide COBROS_ANULAR y manda el motivo por la cola", async () => {
    sv.getJob.mockResolvedValue(
      job({
        status: "RETIRADO",
        balance_due_cents: 0,
        tips: [
          {
            id: "p1",
            kind: "PROPINA",
            amount_cents: 50_000,
            occurred_at: "2030-11-25T15:00:00Z",
            payment_method_id: "m3",
            voided: false,
          },
        ],
      }),
    );
    sv.voidPayment.mockResolvedValue(job({ status: "RETIRADO", balance_due_cents: 0 }));
    renderUi(<JobPageClient id="j1" />);
    await userEvent.click(await screen.findByRole("button", { name: "Anular propina" }));
    await userEvent.type(screen.getByLabelText("Motivo"), "Error de carga");
    await userEvent.click(
      within(screen.getByRole("dialog")).getByRole("button", { name: "Anular propina" }),
    );
    await waitFor(() => expect(sv.voidPayment).toHaveBeenCalledTimes(1));
    expect(sv.voidPayment.mock.calls[0]![1]).toBe("p1");
  });

  it("sin COBROS_ANULAR no se ofrece anular la propina", async () => {
    as(["AGENDA_VER", "COBROS_REGISTRAR"]);
    sv.getJob.mockResolvedValue(
      job({
        status: "RETIRADO",
        balance_due_cents: 0,
        tips: [
          {
            id: "p1",
            kind: "PROPINA",
            amount_cents: 50_000,
            occurred_at: "2030-11-25T15:00:00Z",
            payment_method_id: "m3",
            voided: false,
          },
        ],
      }),
    );
    renderUi(<JobPageClient id="j1" />);
    await screen.findByRole("region", { name: "Propinas" });
    expect(screen.queryByRole("button", { name: "Anular propina" })).not.toBeInTheDocument();
  });
});
