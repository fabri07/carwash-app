/**
 * 7C.2 — Sección Fidelidad, ficha y trabajo (FASE-7C-CONTRATO §7). Cada campo de los formularios
 * cambia lo que se manda (la trampa de `CONFIGURACION` del legacy), cada número del Resumen abre su
 * lista, y el canje no se ofrece sin señal ni con acciones del trabajo sin enviar.
 */
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import userEvent from "@testing-library/user-event";
import { AxiosError, AxiosHeaders, type InternalAxiosRequestConfig } from "axios";

import { CustomerLoyaltySection, parseDelta } from "@/features/fidelidad/CustomerLoyaltySection";
import { FidelidadPageClient } from "@/features/fidelidad/FidelidadPageClient";
import { JobLoyaltyPanel } from "@/features/fidelidad/JobLoyaltyPanel";
import { loyaltyError } from "@/features/fidelidad/format";
import { PromoForm } from "@/features/fidelidad/PromoForm";
import {
  grantDefaults,
  grantSchema,
  promoDefaults,
  promoSchema,
  toGrant,
  toPromoCreate,
  type GrantInput,
  type PromoInput,
} from "@/features/fidelidad/schemas";
import * as fidelidadService from "@/features/fidelidad/service";
import type { Card, Promo, Reward } from "@/features/fidelidad/types";
import type { Job } from "@/features/operacion/types";
import * as clientesService from "@/features/clientes/service";
import { servicesApi } from "@/services/catalog.service";
import { useAuthStore } from "@/stores/authStore";
import type { PermissionCode } from "@/types/api";

jest.mock("next/navigation", () => ({
  useRouter: () => ({ push: jest.fn(), replace: jest.fn() }),
  useSearchParams: () => new URLSearchParams(),
}));
jest.mock("@/features/fidelidad/service");
jest.mock("@/features/clientes/service");
jest.mock("@/services/catalog.service", () => ({
  servicesApi: { list: jest.fn().mockResolvedValue({ items: [], total: 0 }) },
}));
jest.mock("@/services/config.service", () => ({
  getSettings: jest.fn().mockResolvedValue({ timezone: "America/Argentina/Cordoba" }),
  resourcesApi: { list: jest.fn() },
  paymentMethodsApi: { list: jest.fn() },
  vehicleSizesApi: { list: jest.fn() },
}));

const api = jest.mocked(fidelidadService);

const owner = {
  id: "u1",
  email: "dueno@example.com",
  username: null,
  role: "OWNER" as const,
  tenant_id: "t1",
  permission_profile_id: null,
};
function asStaff(permissions: PermissionCode[]) {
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
const page = <T,>(items: T[]) => ({ items, total: items.length, limit: 25, offset: 0 });

function setOnline(value: boolean) {
  Object.defineProperty(navigator, "onLine", { configurable: true, get: () => value });
}

// Radix (switch, checkbox) usa una API que jsdom no trae.
beforeAll(() => {
  global.ResizeObserver = class {
    observe() {}
    unobserve() {}
    disconnect() {}
  };
});

beforeEach(() => {
  jest.clearAllMocks();
  setOnline(true);
  useAuthStore.setState({ user: owner, permissions: [], permissionsLoaded: true });
  api.listPromos.mockResolvedValue(page([]));
  api.listRewards.mockResolvedValue(page([]));
  api.listLoyaltyCustomers.mockResolvedValue(page([]));
  api.getCustomerLoyalty.mockResolvedValue({ cards: [], rewards: [] });
  api.getSummary.mockResolvedValue({
    customers_with_card: 7,
    one_away: 2,
    rewards_available: 3,
    rewards_redeemed: 1,
    rewards_expired: 0,
    reward_cost_cents: 500_000,
    stamped_revenue_cents: 4_000_000,
    visitors: 9,
    returning: 4,
  });
});

const visits: PromoInput = {
  ...promoDefaults(),
  name: "4 + 1",
  visits: "4",
  reward_service_id: "s1",
};

describe("formulario de promo: cada campo cambia lo que se manda", () => {
  const cases: [string, Partial<PromoInput>][] = [
    ["name", { name: "Otra" }],
    ["earn_type", { earn_type: "GASTO", amount: 100_000 }],
    ["visits", { visits: "6" }],
    ["service_ids", { service_ids: ["s1"] }],
    ["card_days", { card_days: "90" }],
    ["reward_days", { reward_days: "30" }],
    ["active", { active: false }],
    ["reward_kind", { reward_kind: "TEXTO", reward_text: "Aromatizante" }],
    ["reward_service_id", { reward_service_id: "s2" }],
  ];
  it.each(cases)("%s", (_field, change) => {
    expect(toPromoCreate({ ...visits, ...change })).not.toEqual(toPromoCreate(visits));
  });

  it.each([
    ["amount", { earn_type: "GASTO", amount: 100_000 }, { amount: 200_000 }],
    [
      "reward_percent",
      { reward_kind: "PORCENTAJE", reward_percent: "20" },
      { reward_percent: "25" },
    ],
    ["reward_amount", { reward_kind: "MONTO", reward_amount: 100 }, { reward_amount: 200 }],
    ["reward_text", { reward_kind: "TEXTO", reward_text: "Uno" }, { reward_text: "Dos" }],
  ] as [string, Partial<PromoInput>, Partial<PromoInput>][])("%s", (_field, base, change) => {
    const before = { ...visits, ...base };
    expect(toPromoCreate({ ...before, ...change })).not.toEqual(toPromoCreate(before));
  });

  it("el porcentaje viaja en puntos básicos y solo va el dato del tipo elegido", () => {
    const rule = toPromoCreate({
      ...visits,
      reward_kind: "PORCENTAJE",
      reward_percent: "20",
    }).rule;
    expect(rule).toMatchObject({ reward_value: 2000, reward_service_id: null, reward_text: null });
  });

  it("no deja guardar sin umbral ni sin premio", () => {
    expect(() => promoSchema.parse({ ...visits, visits: "" })).toThrow();
    expect(() => promoSchema.parse({ ...visits, reward_service_id: "" })).toThrow();
    expect(() => promoSchema.parse(visits)).not.toThrow();
  });
});

describe("regalo a mano", () => {
  const base: GrantInput = { ...grantDefaults("c1"), reason: "x", reward_service_id: "s1" };
  it.each([
    ["customer_id", { customer_id: "c2" }],
    ["transferable", { transferable: true }],
    ["expires_on", { expires_on: "2026-12-31" }],
    ["reason", { reason: "otro" }],
  ] as [string, Partial<GrantInput>][])("%s cambia lo que se manda", (_field, change) => {
    expect(toGrant({ ...base, ...change })).not.toEqual(toGrant(base));
  });

  it("sin cliente tiene que ser vale", () => {
    expect(() => grantSchema.parse({ ...base, customer_id: "" })).toThrow();
    expect(() => grantSchema.parse({ ...base, customer_id: "", transferable: true })).not.toThrow();
  });
});

describe("parseDelta", () => {
  it.each([
    ["3", false, 3],
    ["-2", false, -2],
    ["20.000", true, 2_000_000],
    ["abc", false, null],
    ["0", false, null],
    ["1.5", false, null],
  ])("%s", (text, money, expected) => {
    expect(parseDelta(text as string, money as boolean)).toBe(expected);
  });
});

describe("/fidelidad", () => {
  it("cada número del resumen abre la lista que lo forma", async () => {
    renderUi(<FidelidadPageClient />);
    await userEvent.click(await screen.findByRole("button", { name: /A un paso del premio/ }));
    await waitFor(() =>
      expect(api.listLoyaltyCustomers).toHaveBeenCalledWith(
        expect.objectContaining({ filter: "A_UNO" }),
      ),
    );
    await userEvent.click(screen.getByRole("tab", { name: "Resumen" }));
    await userEvent.click(await screen.findByRole("button", { name: /Premios canjeados/ }));
    await waitFor(() =>
      expect(api.listRewards).toHaveBeenCalledWith(
        expect.objectContaining({ status: "CANJEADO", from: expect.any(String) }),
      ),
    );
  });

  it("con solo REPORTES_VER ve números, sin listas ni promos", async () => {
    asStaff(["REPORTES_VER"]);
    renderUi(<FidelidadPageClient />);
    expect(await screen.findByText("Clientes con tarjeta")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Clientes con tarjeta/ })).toBeNull();
    expect(screen.queryByRole("tab", { name: "Promos" })).toBeNull();
    expect(screen.queryByRole("tab", { name: "Clientes" })).toBeNull();
    expect(api.listPromos).not.toHaveBeenCalled();
  });

  it("sin permisos: aviso, no un error", () => {
    asStaff([]);
    renderUi(<FidelidadPageClient />);
    expect(screen.getByText("No tenés acceso a Fidelidad")).toBeInTheDocument();
  });
});

const job = {
  id: "j1",
  status: "FINALIZADO",
  customer: { id: "c1", name: "Cliente Prueba" },
  reward: null,
  reward_discount_cents: 0,
  total_cents: 1000,
  balance_due_cents: 1000,
} as unknown as Job;

describe("premio en el trabajo", () => {
  beforeEach(() => api.applyReward.mockResolvedValue(job));

  it("canjea por código, en mayúsculas", async () => {
    renderUi(<JobLoyaltyPanel job={job} hasPending={false} />);
    await userEvent.type(screen.getByLabelText("Código de premio o vale"), "p-abc123");
    await userEvent.click(screen.getByRole("button", { name: "Canjear" }));
    await waitFor(() =>
      expect(api.applyReward).toHaveBeenCalledWith("j1", { code: "P-ABC123" }, expect.any(String)),
    );
  });

  it.each([
    ["sin señal", false, false],
    ["con acciones sin enviar", true, true],
  ])("%s no deja canjear", async (_name, online, hasPending) => {
    setOnline(online);
    renderUi(<JobLoyaltyPanel job={job} hasPending={hasPending} />);
    await userEvent.type(screen.getByLabelText("Código de premio o vale"), "abc");
    expect(screen.getByRole("button", { name: "Canjear" })).toBeDisabled();
  });

  it("asigna un cliente por nombre a un trabajo sin cliente", async () => {
    api.assignCustomer.mockResolvedValue(job);
    renderUi(<JobLoyaltyPanel job={{ ...job, customer: null }} hasPending={false} />);
    await userEvent.click(screen.getByRole("button", { name: "Asignar cliente" }));
    await userEvent.type(screen.getByLabelText("Nombre"), "Cliente Prueba");
    await userEvent.click(screen.getByRole("button", { name: "Guardar cliente" }));
    await waitFor(() =>
      expect(api.assignCustomer).toHaveBeenCalledWith(
        "j1",
        { name: "Cliente Prueba", whatsapp_consent: false },
        expect.any(String),
      ),
    );
  });

  it("pagado por completo sin cerrar: un empleado no quita el premio", () => {
    asStaff(["COBROS_REGISTRAR"]);
    renderUi(
      <JobLoyaltyPanel
        job={{ ...job, status: "PRESENTE", balance_due_cents: 0, reward: prize } as unknown as Job}
        hasPending={false}
      />,
    );
    expect(screen.queryByRole("button", { name: "Quitar premio" })).toBeNull();
  });

  it("pagado por completo: el dueño ve la deuda que queda y da el motivo", async () => {
    api.removeReward.mockResolvedValue(job);
    renderUi(
      <JobLoyaltyPanel
        job={
          {
            ...job,
            status: "PRESENTE",
            balance_due_cents: 0,
            reward_discount_cents: 1_300_000,
            reward: prize,
          } as unknown as Job
        }
        hasPending={false}
      />,
    );
    await userEvent.click(screen.getByRole("button", { name: "Quitar premio" }));
    expect(screen.getByText(/queda una deuda de \$\s*13\.000/)).toBeInTheDocument();
    expect(api.removeReward).not.toHaveBeenCalled();
    await userEvent.type(screen.getByLabelText("Motivo"), "se canjeó por error");
    const [, confirm] = screen.getAllByRole("button", { name: "Quitar premio", hidden: true });
    await userEvent.click(confirm!);
    await waitFor(() =>
      expect(api.removeReward).toHaveBeenCalledWith(
        "j1",
        "se canjeó por error",
        expect.any(String),
      ),
    );
  });

  it("cobrado con deuda: el dueño puede volver a canjear", () => {
    renderUi(<JobLoyaltyPanel job={{ ...job, status: "COBRADO" }} hasPending={false} />);
    expect(screen.getByLabelText("Código de premio o vale")).toBeInTheDocument();
  });

  it.each([
    ["un empleado, con deuda", 1000, true],
    ["el dueño, sin deuda", 0, false],
  ])("cobrado: no ofrece canjear a %s", (_name, balance, staff) => {
    if (staff) asStaff(["COBROS_REGISTRAR"]);
    renderUi(
      <JobLoyaltyPanel
        job={{ ...job, status: "COBRADO", balance_due_cents: balance }}
        hasPending={false}
      />,
    );
    expect(screen.queryByLabelText("Código de premio o vale")).toBeNull();
  });

  it("cobrado: un empleado no quita el premio", () => {
    asStaff(["COBROS_REGISTRAR"]);
    const reward = {
      id: "r1",
      code: "ABC",
      kind: "MONTO",
      reward_value: 100,
      reward_service_id: null,
      reward_text: null,
    };
    renderUi(
      <JobLoyaltyPanel
        job={{ ...job, status: "COBRADO", reward } as unknown as Job}
        hasPending={false}
      />,
    );
    expect(screen.getByText(/Premio:/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Quitar premio" })).toBeNull();
  });
});

const promo: Promo = {
  id: "p1",
  name: "Cuatro",
  earn_type: "VISITAS",
  active: true,
  open_cards: 5,
  rule: {
    threshold: 4,
    service_ids: [],
    card_days: null,
    reward_days: null,
    reward_kind: "TEXTO",
    reward_value: null,
    reward_service_id: null,
    reward_text: "Aromatizante",
  },
};
const prize = {
  id: "r1",
  code: "P-ABC",
  kind: "MONTO",
  reward_value: 100_000,
  reward_service_id: null,
  reward_text: null,
  status: "DISPONIBLE",
  expired: false,
  transferable: false,
  expires_on: "2026-12-31",
  customer_name: "Cliente Prueba",
  discount_cents: 0,
} as unknown as Reward;
const stampCard: Card = {
  card_id: "k1",
  promo_id: "p1",
  promo_name: "Cuatro",
  earn_type: "VISITAS",
  progress: 2,
  threshold: 4,
  opened_on: "2026-12-01",
  expires_on: "2027-03-01",
  completed: false,
  expired: false,
  needs_review: true,
};

describe("promos del dueño", () => {
  beforeEach(() => api.listPromos.mockResolvedValue(page([promo])));
  async function openTab() {
    renderUi(<FidelidadPageClient />);
    await userEvent.click(screen.getByRole("tab", { name: "Promos" }));
    await screen.findByText("Cuatro");
  }

  it("apaga una promo", async () => {
    await openTab();
    await userEvent.click(screen.getByRole("button", { name: "Apagar Cuatro" }));
    await waitFor(() => expect(api.setPromoActive).toHaveBeenCalledWith("p1", false));
  });

  it("al eliminar dice cuántas tarjetas se descartan", async () => {
    await openTab();
    await userEvent.click(screen.getByRole("button", { name: "Eliminar Cuatro" }));
    expect(screen.getByText(/Se descartan 5 tarjetas/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Eliminar" }));
    await waitFor(() => expect(api.deletePromo).toHaveBeenCalledWith("p1"));
  });

  it("editar manda la regla sin cambiar cómo se gana", async () => {
    await openTab();
    await userEvent.click(screen.getByRole("button", { name: "Editar Cuatro" }));
    expect(screen.queryByLabelText("Cómo se gana")).toBeNull();
    const visitsField = screen.getByLabelText("Visitas para ganar el premio");
    await userEvent.clear(visitsField);
    await userEvent.type(visitsField, "6");
    await userEvent.click(screen.getByRole("button", { name: "Guardar cambios" }));
    await waitFor(() =>
      expect(api.updatePromo).toHaveBeenCalledWith(
        "p1",
        expect.objectContaining({ rule: expect.objectContaining({ threshold: 6 }) }),
      ),
    );
  });
});

describe("premios y ficha", () => {
  it("el dueño anula un premio con motivo", async () => {
    api.listRewards.mockResolvedValue(page([prize]));
    renderUi(<FidelidadPageClient />);
    await userEvent.click(screen.getByRole("tab", { name: "Premios" }));
    await userEvent.click(await screen.findByRole("button", { name: "Anular P-ABC" }));
    await userEvent.type(screen.getByLabelText("Motivo"), "error");
    await userEvent.click(screen.getByRole("button", { name: "Anular premio" }));
    await waitFor(() =>
      expect(api.voidReward).toHaveBeenCalledWith("r1", "error", expect.any(String)),
    );
  });

  it("la ficha muestra tarjeta y premio, y carga sellos con motivo", async () => {
    api.getCustomerLoyalty.mockResolvedValue({ cards: [stampCard], rewards: [prize] });
    api.listPromos.mockResolvedValue(page([promo]));
    renderUi(<CustomerLoyaltySection customerId="c1" />);
    expect(await screen.findByText("2 de 4 visitas")).toBeInTheDocument();
    expect(screen.getByText("Revisar")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Cargar sellos" }));
    await userEvent.selectOptions(screen.getByLabelText("Promo"), "p1");
    await userEvent.type(screen.getByLabelText("Visitas"), "2");
    await userEvent.type(screen.getByLabelText("Motivo"), "tarjeta de papel");
    await userEvent.click(screen.getByRole("button", { name: "Guardar" }));
    await waitFor(() =>
      expect(api.adjustStamps).toHaveBeenCalledWith(
        "c1",
        { promo_id: "p1", delta: 2, reason: "tarjeta de papel" },
        expect.any(String),
      ),
    );
  });

  it("un empleado ve la ficha sin las acciones del dueño", async () => {
    asStaff(["CLIENTES_VER"]);
    api.getCustomerLoyalty.mockResolvedValue({ cards: [stampCard], rewards: [prize] });
    renderUi(<CustomerLoyaltySection customerId="c1" />);
    await screen.findByText("2 de 4 visitas");
    for (const name of ["Cargar sellos", "Recalcular", "Regalar premio", "Anular P-ABC"]) {
      expect(screen.queryByRole("button", { name })).toBeNull();
    }
  });

  it("la lista de trabajos que sumaron sale del número del resumen", async () => {
    api.getStampedJobs.mockResolvedValue({
      items: [
        {
          job_id: "j9",
          customer_name: "Cliente Prueba",
          arrived_at: "2026-12-10T12:00:00Z",
          amount_cents: 4_000_000,
        },
      ],
      total: 1,
      limit: 25,
      offset: 0,
      total_cents: 4_000_000,
      has_more: false,
    });
    renderUi(<FidelidadPageClient />);
    await userEvent.click(
      await screen.findByRole("button", { name: /Plata de trabajos que sumaron/ }),
    );
    expect(await screen.findByText(/Trabajos que sumaron:/)).toBeInTheDocument();
  });

  it("quita el premio antes de cobrar, sin pedir motivo", async () => {
    api.removeReward.mockResolvedValue(job);
    renderUi(
      <JobLoyaltyPanel job={{ ...job, reward: prize } as unknown as Job} hasPending={false} />,
    );
    await userEvent.click(screen.getByRole("button", { name: "Quitar premio" }));
    await waitFor(() =>
      expect(api.removeReward).toHaveBeenCalledWith("j1", null, expect.any(String)),
    );
  });
});

describe("regalar y listar", () => {
  it("el dueño regala un vale sin cliente", async () => {
    api.grantReward.mockResolvedValue(prize);
    renderUi(<FidelidadPageClient />);
    await userEvent.click(screen.getByRole("tab", { name: "Premios" }));
    await userEvent.click(screen.getByRole("button", { name: "Regalar premio" }));
    await userEvent.click(screen.getByRole("switch"));
    await userEvent.selectOptions(screen.getByLabelText("Premio"), "TEXTO");
    await userEvent.type(screen.getByLabelText("Premio escrito"), "Aromatizante");
    await userEvent.type(screen.getByLabelText("Motivo"), "rifa");
    await userEvent.click(screen.getByRole("button", { name: "Regalar" }));
    await waitFor(() =>
      expect(api.grantReward).toHaveBeenCalledWith(
        expect.objectContaining({ customer_id: null, transferable: true, text: "Aromatizante" }),
        expect.any(String),
      ),
    );
  });

  it("elige el cliente del regalo buscándolo", async () => {
    jest.mocked(clientesService.searchCustomers).mockResolvedValue({
      ...page([{ id: "c9", name: "Persona Prueba" }]),
      has_more: false,
    } as never);
    renderUi(<FidelidadPageClient />);
    await userEvent.click(screen.getByRole("tab", { name: "Premios" }));
    await userEvent.click(screen.getByRole("button", { name: "Regalar premio" }));
    await userEvent.type(screen.getByLabelText("Buscar cliente"), "per");
    await userEvent.click(await screen.findByRole("button", { name: "Persona Prueba" }));
    expect(screen.getByText("Cliente: Persona Prueba")).toBeInTheDocument();
  });

  it("los clientes se filtran por inactivos con sus días", async () => {
    api.listLoyaltyCustomers.mockResolvedValue(
      page([
        {
          customer_id: "c1",
          name: "Cliente Prueba",
          phone_e164: null,
          cards: [stampCard],
          available_rewards: 1,
          last_visit: "2026-11-01",
        },
      ]),
    );
    renderUi(<FidelidadPageClient />);
    await userEvent.click(screen.getByRole("tab", { name: "Clientes" }));
    await userEvent.selectOptions(screen.getByLabelText("Mostrar"), "INACTIVOS");
    await waitFor(() =>
      expect(api.listLoyaltyCustomers).toHaveBeenCalledWith(
        expect.objectContaining({ filter: "INACTIVOS", days: 30 }),
      ),
    );
    expect(await screen.findByText(/Última visita 01\/11\/2026/)).toBeInTheDocument();
  });
});

describe("hallazgos de la revisión", () => {
  it("reintentar un regalo que ya se guardó cuenta como hecho", async () => {
    const config = { headers: new AxiosHeaders() } as InternalAxiosRequestConfig;
    api.grantReward.mockRejectedValue(
      new AxiosError("x", "ERR_BAD_REQUEST", config, null, {
        status: 409,
        data: { detail: { code: "DUPLICATE_IDEMPOTENT", message: "x" } },
        statusText: "",
        headers: {},
        config,
      }),
    );
    renderUi(<FidelidadPageClient />);
    await userEvent.click(screen.getByRole("tab", { name: "Premios" }));
    await userEvent.click(screen.getByRole("button", { name: "Regalar premio" }));
    await userEvent.click(screen.getByRole("switch"));
    await userEvent.selectOptions(screen.getByLabelText("Premio"), "TEXTO");
    await userEvent.type(screen.getByLabelText("Premio escrito"), "Aromatizante");
    await userEvent.type(screen.getByLabelText("Motivo"), "rifa");
    await userEvent.click(screen.getByRole("button", { name: "Regalar" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  });

  it("usa los mismos topes de texto que el servidor", () => {
    const name = (n: number) => ({ ...promoDefaults(), visits: "4", name: "a".repeat(n) });
    const base = { ...name(60), reward_kind: "TEXTO" as const };
    expect(() => promoSchema.parse({ ...base, reward_text: "b".repeat(120) })).not.toThrow();
    expect(() => promoSchema.parse({ ...base, reward_text: "b".repeat(121) })).toThrow();
    expect(() => promoSchema.parse({ ...base, name: "a".repeat(61), reward_text: "b" })).toThrow();
  });

  it("un servicio anulado de la promo se puede sacar", async () => {
    jest.mocked(servicesApi.list).mockResolvedValue({
      items: [{ id: "sv-vivo", name: "Lavado" }],
      total: 1,
    } as never);
    const onSubmit = jest.fn().mockResolvedValue(undefined);
    renderUi(
      <PromoForm
        promo={{ ...promo, rule: { ...promo.rule, service_ids: ["sv-anulado"] } }}
        onSubmit={onSubmit}
        onCancel={() => undefined}
      />,
    );
    await userEvent.click(await screen.findByRole("checkbox", { name: /Servicio anulado/ }));
    await userEvent.click(screen.getByRole("button", { name: "Guardar cambios" }));
    await waitFor(() => expect(onSubmit).toHaveBeenCalled());
    expect(onSubmit.mock.calls[0]![0].service_ids).toEqual([]);
  });
});

describe("hallazgos del T3", () => {
  const withReward = { ...job, reward: prize, reward_discount_cents: 100 } as unknown as Job;
  const lost = () => Promise.reject(new AxiosError("sin respuesta", "ERR_NETWORK"));
  const panel = (j: Job) => <JobLoyaltyPanel job={j} hasPending={false} />;
  function rerenderable(first: Job) {
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const wrap = (j: Job) => <QueryClientProvider client={qc}>{panel(j)}</QueryClientProvider>;
    const view = render(wrap(first));
    return (j: Job) => view.rerender(wrap(j));
  }

  it("quitar premio: reintentar usa la misma clave; si el premio cambió, una nueva", async () => {
    api.removeReward.mockImplementation(lost);
    const show = rerenderable(withReward);
    const remove = () => userEvent.click(screen.getByRole("button", { name: "Quitar premio" }));
    await remove();
    await remove();
    show(job); // el trabajo se releyó: el quitado sí había llegado
    show(withReward); // y se volvió a canjear
    await remove();
    const keys = api.removeReward.mock.calls.map((c) => c[2]);
    expect(keys[1]).toBe(keys[0]);
    expect(keys[2]).not.toBe(keys[0]);
  });

  it("canje: después de que el premio se puso y se quitó, la clave es nueva", async () => {
    api.applyReward.mockImplementation(lost);
    const show = rerenderable(job);
    const redeem = async () => {
      await userEvent.clear(screen.getByLabelText("Código de premio o vale"));
      await userEvent.type(screen.getByLabelText("Código de premio o vale"), "abc");
      await userEvent.click(screen.getByRole("button", { name: "Canjear" }));
    };
    await redeem();
    show(withReward);
    show(job);
    await redeem();
    const keys = api.applyReward.mock.calls.map((c) => c[2]);
    expect(keys[1]).not.toBe(keys[0]);
  });

  it("si el cliente sí se guardó, el formulario se cierra y no se puede mandar dos veces", async () => {
    api.assignCustomer.mockImplementation(lost);
    const show = rerenderable(job);
    await userEvent.click(screen.getByRole("button", { name: "Cambiar cliente" }));
    await userEvent.type(screen.getByLabelText("Motivo del cambio"), "error");
    await userEvent.type(screen.getByLabelText("Nombre"), "Otra persona");
    await userEvent.click(screen.getByRole("button", { name: "Guardar cliente" }));
    show({ ...job, customer: { id: "c2", name: "Otra persona" } } as unknown as Job);
    expect(screen.queryByRole("button", { name: "Guardar cliente" })).toBeNull();
  });

  it("si el quitado sí llegó, el diálogo se cierra al releer y no se reabre", async () => {
    const paid = { ...withReward, balance_due_cents: 0 } as Job;
    const show = rerenderable(paid);
    await userEvent.click(screen.getByRole("button", { name: "Quitar premio" }));
    expect(screen.getByRole("dialog")).toBeInTheDocument();
    show(job);
    expect(screen.queryByRole("dialog")).toBeNull();
    show(paid);
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("un premio escrito en un trabajo pagado no habla de una deuda de $0", async () => {
    renderUi(panel({ ...withReward, balance_due_cents: 0, reward_discount_cents: 0 } as Job));
    await userEvent.click(screen.getByRole("button", { name: "Quitar premio" }));
    expect(screen.getByText(/ya está pagado/)).toBeInTheDocument();
    expect(screen.queryByText(/deuda/)).toBeNull();
  });

  it("un servicio de regalo anulado se avisa y hay que elegir otro", async () => {
    jest.mocked(servicesApi.list).mockResolvedValue({
      items: [{ id: "sv-vivo", name: "Lavado" }],
      total: 1,
    } as never);
    const onSubmit = jest.fn().mockResolvedValue(undefined);
    renderUi(
      <PromoForm
        promo={{
          ...promo,
          rule: {
            ...promo.rule,
            reward_kind: "SERVICIO_GRATIS",
            reward_service_id: "sv-anulado",
            reward_text: null,
          },
        }}
        onSubmit={onSubmit}
        onCancel={() => undefined}
      />,
    );
    expect(await screen.findByText(/servicio que se regalaba fue anulado/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Guardar cambios" }));
    expect(await screen.findByText("Elegí el servicio")).toBeInTheDocument();
    expect(onSubmit).not.toHaveBeenCalled();
    await userEvent.selectOptions(screen.getByLabelText("Premio"), "PORCENTAJE");
    expect(screen.queryByText(/servicio que se regalaba fue anulado/)).toBeNull();
    await userEvent.selectOptions(screen.getByLabelText("Premio"), "SERVICIO_GRATIS");
    await userEvent.selectOptions(screen.getByLabelText("Servicio que se regala"), "sv-vivo");
    await userEvent.click(screen.getByRole("button", { name: "Guardar cambios" }));
    await waitFor(() => expect(onSubmit).toHaveBeenCalled());
  });

  it.each([
    ["the expiry date cannot be in the past", /fecha pasada/],
    ["there are no stamps to remove", /No tiene sellos para quitar/],
  ])("traduce «%s»", (message, expected) => {
    const config = { headers: new AxiosHeaders() } as InternalAxiosRequestConfig;
    const error = new AxiosError("x", "ERR_BAD_REQUEST", config, null, {
      status: 422,
      data: { detail: { code: "GUARD_FAILED", message } },
      statusText: "",
      headers: {},
      config,
    });
    expect(loyaltyError(error)).toMatch(expected);
  });

  it("la lista de trabajos que sumaron vuelve a la primera página al cambiar las fechas", async () => {
    api.getStampedJobs.mockResolvedValue({
      items: [
        {
          job_id: "j1",
          customer_name: "Demo",
          arrived_at: "2026-12-01T12:00:00Z",
          amount_cents: 1,
        },
      ],
      total: 40,
      total_cents: 40,
      limit: 25,
      offset: 0,
    } as never);
    renderUi(<FidelidadPageClient />);
    await userEvent.click(await screen.findByRole("button", { name: /trabajos que sumaron/ }));
    await userEvent.click(await screen.findByRole("button", { name: /siguiente/ }));
    await waitFor(() =>
      expect(api.getStampedJobs).toHaveBeenLastCalledWith(expect.objectContaining({ offset: 25 })),
    );
    fireEvent.change(screen.getByLabelText("Desde"), { target: { value: "2026-11-15" } });
    await waitFor(() =>
      expect(api.getStampedJobs).toHaveBeenLastCalledWith(
        expect.objectContaining({ from: "2026-11-15", offset: 0 }),
      ),
    );
  });
});
