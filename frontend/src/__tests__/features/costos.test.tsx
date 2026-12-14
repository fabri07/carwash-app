/**
 * 7B.2 — Pantallas de costos: /gastos (gasto y retiro), /empleados («Personal», solo dueño) y /resumen
 * (FASE-7B-CONTRATO §2, §3, §5, §7). Sin permiso no se ve un error: se ve «No tenés acceso…».
 */
import { act, render, screen, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import userEvent from "@testing-library/user-event";
import { AxiosError } from "axios";

import { EmpleadosPageClient } from "@/features/empleados/EmpleadosPageClient";
import * as staffService from "@/features/empleados/service";
import { StaffPaymentForm } from "@/features/empleados/StaffPaymentForm";
import { GastosPageClient } from "@/features/gastos/GastosPageClient";
import * as gastosService from "@/features/gastos/service";
import { useGastosOfflineSync } from "@/features/gastos/useGastosOffline";
import { ResumenPageClient } from "@/features/resumen/ResumenPageClient";
import * as resumenService from "@/features/resumen/service";
import { getSettings, paymentMethodsApi } from "@/services/config.service";
import { useAuthStore } from "@/stores/authStore";
import { useOfflineQueueStore } from "@/stores/offlineQueueStore";
import type { PaymentMethod, PermissionCode } from "@/types/api";

jest.mock("next/navigation", () => ({
  useRouter: () => ({ push: jest.fn(), replace: jest.fn() }),
  useSearchParams: () => new URLSearchParams(),
}));
jest.mock("@/features/gastos/service");
jest.mock("@/features/empleados/service");
jest.mock("@/features/resumen/service");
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

const gastos = gastosService as jest.Mocked<typeof gastosService>;
const staff = staffService as jest.Mocked<typeof staffService>;
const resumen = resumenService as jest.Mocked<typeof resumenService>;

const page = <T,>(items: T[]) => ({ items, total: items.length, limit: 200, offset: 0 });
const method = (id: string, label: string, forExpense: boolean): PaymentMethod =>
  ({
    id,
    code: label.toUpperCase(),
    label,
    for_income: true,
    for_expense: forExpense,
    commission_bps: 0,
    settlement_account: null,
    tenant_id: "t1",
    created_at: "2026-11-05T00:00:00Z",
    updated_at: "2026-11-05T00:00:00Z",
  }) as PaymentMethod;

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

// Radix (checkbox, dialog) usa APIs que jsdom no trae.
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

beforeEach(() => {
  jest.clearAllMocks();
  useOfflineQueueStore.setState({ items: [], failed: [] });
  useAuthStore.setState({ user: owner, permissions: [], permissionsLoaded: true });
  (getSettings as jest.Mock).mockResolvedValue({ timezone: "America/Argentina/Cordoba" });
  (paymentMethodsApi.list as jest.Mock).mockResolvedValue(
    page([method("m1", "Efectivo", true), method("m2", "Tarjeta", false)]),
  );
  gastos.listExpenses.mockResolvedValue(page([]) as never);
  gastos.listWithdrawals.mockResolvedValue(page([]) as never);
  gastos.listExpenseCategories.mockResolvedValue(page([{ category: "Insumos", uses: 3 }]) as never);
  staff.listEmployees.mockResolvedValue(
    page([{ id: "e1", name: "Ana", active: true, notes: null, user_id: null }]) as never,
  );
  staff.listStaffPayments.mockResolvedValue(page([]) as never);
});

describe("sin permiso: pantalla amable, nunca un error", () => {
  it("/gastos sin GASTOS_REGISTRAR muestra «No tenés acceso» y no pide nada", async () => {
    asStaff(["CAJA_VER"]);
    renderUi(<GastosPageClient />);
    expect(await screen.findByText("No tenés acceso a los gastos")).toBeInTheDocument();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    expect(gastos.listExpenses).not.toHaveBeenCalled();
  });

  it("/empleados es solo del dueño: ni con todos los permisos entra un empleado", async () => {
    asStaff(["GASTOS_REGISTRAR", "REPORTES_VER", "CAJA_VER"]);
    renderUi(<EmpleadosPageClient />);
    expect(
      await screen.findByText("No tenés acceso a la pantalla de Personal"),
    ).toBeInTheDocument();
    expect(staff.listEmployees).not.toHaveBeenCalled();
  });

  it("/resumen sin REPORTES_VER muestra «No tenés acceso»", async () => {
    asStaff(["GASTOS_REGISTRAR"]);
    renderUi(<ResumenPageClient />);
    expect(await screen.findByText("No tenés acceso a la pantalla de Resumen")).toBeInTheDocument();
    expect(resumen.getResult).not.toHaveBeenCalled();
  });
});

describe("/gastos", () => {
  it("sin ningún medio con egresos explica qué activar y enlaza a Configuración", async () => {
    (paymentMethodsApi.list as jest.Mock).mockResolvedValue(page([method("m2", "Tarjeta", false)]));
    renderUi(<GastosPageClient />);
    const link = await screen.findByRole("link", { name: /Medios de pago/ });
    expect(link).toHaveAttribute("href", "/configuracion");
    expect(screen.queryByRole("button", { name: "Guardar gasto" })).not.toBeInTheDocument();
  });

  it("carga un gasto con importe argentino, en centavos y con su Idempotency-Key", async () => {
    gastos.createExpense.mockResolvedValue({ id: "x1" } as never);
    renderUi(<GastosPageClient />);
    await userEvent.type(await screen.findByLabelText("Categoría"), "Insumos");
    await userEvent.type(screen.getByLabelText("Importe"), "1.500,50");
    await userEvent.click(screen.getByRole("button", { name: "Guardar gasto" }));
    await waitFor(() => expect(gastos.createExpense).toHaveBeenCalledTimes(1));
    const [body, key] = gastos.createExpense.mock.calls[0]!;
    expect(body).toMatchObject({
      category: "Insumos",
      amount_cents: 150050,
      payment_method_id: "m1",
    });
    expect(typeof key).toBe("string");
    expect(await screen.findByText("Gasto guardado.")).toBeInTheDocument();
  });

  it("sin señal el gasto queda en la cola y se avisa; con la misma clave, no se duplica", async () => {
    gastos.createExpense.mockRejectedValue(new AxiosError("Network Error", "ERR_NETWORK"));
    renderUi(<GastosPageClient />);
    await userEvent.type(await screen.findByLabelText("Categoría"), "Insumos");
    await userEvent.type(screen.getByLabelText("Importe"), "2.000");
    await userEvent.click(screen.getByRole("button", { name: "Guardar gasto" }));
    expect(await screen.findByText(/Sin señal: el gasto quedó guardado/)).toBeInTheDocument();
    const queued = useOfflineQueueStore.getState().items;
    expect(queued).toHaveLength(1);
    expect(queued[0]!.kind).toBe("gastos.alta");
  });

  it("no deja guardar un importe en cero y lo dice", async () => {
    renderUi(<GastosPageClient />);
    await userEvent.type(await screen.findByLabelText("Categoría"), "Insumos");
    await userEvent.type(screen.getByLabelText("Importe"), "0");
    await userEvent.click(screen.getByRole("button", { name: "Guardar gasto" }));
    expect(await screen.findByText(/importe mayor a cero/)).toBeInTheDocument();
    expect(gastos.createExpense).not.toHaveBeenCalled();
  });

  it("el retiro y su pestaña son solo del dueño", async () => {
    asStaff(["GASTOS_REGISTRAR"]);
    const { unmount } = renderUi(<GastosPageClient />);
    await screen.findByRole("button", { name: "Guardar gasto" });
    expect(screen.queryByRole("tab", { name: "Retiros del dueño" })).not.toBeInTheDocument();
    unmount();

    useAuthStore.setState({ user: owner, permissions: [], permissionsLoaded: true });
    renderUi(<GastosPageClient />);
    await userEvent.click(await screen.findByRole("tab", { name: "Retiros del dueño" }));
    expect(await screen.findByRole("button", { name: "Guardar retiro" })).toBeInTheDocument();
    expect(screen.getByText(/no cambia el resultado operativo/)).toBeInTheDocument();
  });

  it("anular un gasto pide el motivo", async () => {
    gastos.listExpenses.mockResolvedValue(
      page([
        {
          id: "x1",
          expense_date: "2026-12-01",
          category: "Insumos",
          description: null,
          amount_cents: 500000,
          payment_method_id: "m1",
          payment_method_label: "Efectivo",
          notes: null,
          voided: false,
        },
      ]) as never,
    );
    gastos.voidExpense.mockResolvedValue({} as never);
    renderUi(<GastosPageClient />);
    await userEvent.click(await screen.findByRole("button", { name: "Anular" }));
    await userEvent.type(await screen.findByLabelText("Motivo"), "me equivoqué de monto");
    await userEvent.click(screen.getByRole("button", { name: "Anular", hidden: false }));
    await waitFor(() =>
      expect(gastos.voidExpense).toHaveBeenCalledWith("x1", "me equivoqué de monto"),
    );
  });
});

describe("/gastos: lo que todavía no llegó al servidor", () => {
  const queuedExpense = (over: Record<string, unknown> = {}) => ({
    id: "k1",
    userId: "u1",
    tenantId: "t1",
    kind: "gastos.alta",
    payload: {
      expense_date: "2026-11-05",
      category: "Insumos",
      amount_cents: 10_000,
      payment_method_id: "m1",
    },
    createdAt: "2026-11-05T12:00:00Z",
    attempts: 0,
    ...over,
  });

  /** La pantalla con el envío automático montado, como en el layout `(protected)`. */
  function ConEnvio() {
    useGastosOfflineSync();
    return <GastosPageClient />;
  }

  it("sin señal se ve en la lista como pendiente y, al enviarse, se va junto con el aviso", async () => {
    gastos.createExpense.mockRejectedValue(new AxiosError("Network Error", "ERR_NETWORK"));
    renderUi(<ConEnvio />);
    await userEvent.type(await screen.findByLabelText("Importe"), "100");
    await userEvent.type(screen.getByLabelText("Categoría"), "Insumos");
    await userEvent.click(screen.getByRole("button", { name: "Guardar gasto" }));

    const list = await screen.findByRole("list", { name: "Gastos sin enviar" });
    expect(list).toHaveTextContent("Insumos");
    expect(list).toHaveTextContent("100,00");
    expect(list).toHaveTextContent("Pendiente de envío");
    expect(screen.queryByText("No hay gastos en este período.")).not.toBeInTheDocument();
    expect(screen.getByText(/Sin señal: el gasto quedó guardado/)).toBeInTheDocument();

    gastos.createExpense.mockResolvedValue({ id: "x1" } as never);
    act(() => void window.dispatchEvent(new Event("online")));

    await waitFor(() =>
      expect(screen.queryByRole("list", { name: "Gastos sin enviar" })).not.toBeInTheDocument(),
    );
    expect(screen.queryByText(/Sin señal/)).not.toBeInTheDocument();
  });

  it("al reabrir la app, lo que quedó en cola se envía solo con la misma clave", async () => {
    useOfflineQueueStore.setState({ items: [queuedExpense()] });
    gastos.createExpense.mockResolvedValue({ id: "x1" } as never);
    renderUi(<ConEnvio />);
    await waitFor(() => expect(useOfflineQueueStore.getState().items).toHaveLength(0));
    expect(gastos.createExpense).toHaveBeenCalledTimes(1);
    expect(gastos.createExpense.mock.calls[0]![1]).toBe("k1");
  });

  it("un gasto rechazado por el servidor queda a la vista y se puede descartar", async () => {
    useOfflineQueueStore.setState({
      failed: [{ ...queuedExpense(), failedAt: "2026-11-05T12:05:00Z", status: 422 }],
    });
    renderUi(<GastosPageClient />);
    const list = await screen.findByRole("list", { name: "Gastos sin enviar" });
    expect(list).toHaveTextContent("No se pudo enviar");
    await userEvent.click(screen.getByRole("button", { name: "Descartar" }));
    expect(useOfflineQueueStore.getState().failed).toHaveLength(0);
  });

  it("no muestra lo que quedó en cola de otra persona en el mismo equipo", async () => {
    useOfflineQueueStore.setState({ items: [queuedExpense({ userId: "otra" })] });
    renderUi(<GastosPageClient />);
    expect(await screen.findByText("No hay gastos en este período.")).toBeInTheDocument();
    expect(screen.queryByRole("list", { name: "Gastos sin enviar" })).not.toBeInTheDocument();
  });
});

describe("/empleados (Personal)", () => {
  const pendiente = {
    id: "p1",
    employee_id: "e1",
    employee_name: "Ana",
    amount_cents: 800000,
    period_from: "2026-11-24",
    period_to: "2026-11-30",
    modality: "POR_DIA",
    is_tip_share: false,
    notes: null,
    paid_at: null,
    payment_method_id: null,
    status: "PENDIENTE",
    voided: false,
  };

  it("«Marcar pagado» abre un diálogo encima de la pantalla, no al final de la lista", async () => {
    staff.listStaffPayments.mockResolvedValue(page([pendiente]) as never);
    const { container } = renderUi(<EmpleadosPageClient />);
    await userEvent.click(await screen.findByRole("button", { name: "Marcar pagado" }));
    const dialog = await screen.findByRole("dialog", { name: /a Ana/ });
    expect(container).not.toContainElement(dialog);
  });

  it("al marcarlo pagado se va el aviso de «cargado como pendiente»", async () => {
    staff.listStaffPayments.mockResolvedValue(page([pendiente]) as never);
    staff.createStaffPayment.mockResolvedValue({} as never);
    staff.payStaffPayment.mockResolvedValue({} as never);
    renderUi(<EmpleadosPageClient />);
    await userEvent.type(await screen.findByLabelText("Importe"), "100");
    await userEvent.click(screen.getByRole("button", { name: "Cargar pago" }));
    expect(await screen.findByText(/Pago cargado como pendiente/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Marcar pagado" }));
    await userEvent.click(await screen.findByRole("button", { name: "Confirmar pago" }));
    await waitFor(() =>
      expect(screen.queryByText(/Pago cargado como pendiente/)).not.toBeInTheDocument(),
    );
  });

  it("un reparto que pasa la bolsa dice cuánto queda de propinas", async () => {
    staff.createStaffPayment.mockRejectedValue(
      new AxiosError("422", "ERR_BAD_REQUEST", undefined, undefined, {
        status: 422,
        data: { detail: { code: "TIP_POOL_EXCEEDED", message: "x", available_cents: 100000 } },
      } as never),
    );
    renderUi(<EmpleadosPageClient />);
    await userEvent.type(await screen.findByLabelText("Importe"), "5000");
    await userEvent.click(screen.getByRole("button", { name: "Cargar pago" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Solo quedan $ 1.000,00 de propinas sin repartir en ese período.",
    );
  });

  it("un pago pendiente se marca pagado eligiendo el medio y la fecha", async () => {
    staff.listStaffPayments.mockResolvedValue(page([pendiente]) as never);
    staff.payStaffPayment.mockResolvedValue({} as never);
    renderUi(<EmpleadosPageClient />);
    await userEvent.click(await screen.findByRole("button", { name: "Marcar pagado" }));
    await userEvent.click(await screen.findByRole("button", { name: "Confirmar pago" }));
    await waitFor(() => expect(staff.payStaffPayment).toHaveBeenCalledTimes(1));
    const [id, body, key] = staff.payStaffPayment.mock.calls[0]!;
    expect(id).toBe("p1");
    expect(body.payment_method_id).toBe("m1");
    expect(typeof key).toBe("string");
  });

  it("aclara que no es lo mismo que Configuración → Equipo", async () => {
    renderUi(<EmpleadosPageClient />);
    expect(await screen.findByText(/Configuración → Equipo/)).toBeInTheDocument();
  });
});

describe("pago al personal", () => {
  it("si dan de baja a la persona elegida, pasa a la siguiente", async () => {
    staff.createStaffPayment.mockResolvedValue({} as never);
    const qc = new QueryClient();
    const form = (employees: { id: string; name: string }[]) => (
      <QueryClientProvider client={qc}>
        <StaffPaymentForm
          today="2026-11-30"
          employees={employees}
          onSaved={() => Promise.resolve()}
          settled={0}
        />
      </QueryClientProvider>
    );
    const ana = { id: "e1", name: "Ana" };
    const beto = { id: "e2", name: "Beto" };
    const view = render(form([ana, beto]));
    view.rerender(form([beto]));
    await userEvent.type(screen.getByLabelText("Importe"), "8000");
    await userEvent.click(screen.getByRole("button", { name: "Cargar pago" }));
    await waitFor(() => expect(staff.createStaffPayment).toHaveBeenCalled());
    expect(staff.createStaffPayment.mock.calls[0]![0].employee_id).toBe("e2");
  });
});

describe("/resumen", () => {
  const result = {
    date_from: "2026-12-01",
    date_to: "2026-12-02",
    timezone: "America/Argentina/Cordoba",
    collected_cents: 1_000_000,
    tips_cents: 100_000,
    income_cents: 1_100_000,
    commissions_cents: 20_000,
    expenses_cents: 300_000,
    staff_paid_cents: 200_000,
    operating_result_cents: 580_000,
    withdrawals_cents: 100_000,
    available_cents: 480_000,
    invoiced_cents: 1_200_000,
    staff_pending_cents: 50_000,
    expenses_by_category: [{ category: "Insumos", amount_cents: 300_000, count: 2 }],
  };

  it("muestra la cuenta completa y los retiros solo restan del disponible", async () => {
    resumen.getResult.mockResolvedValue(result);
    renderUi(<ResumenPageClient />);
    expect(await screen.findByText("$ 5.800,00")).toBeInTheDocument(); // resultado operativo
    expect(screen.getByText("$ 4.800,00")).toBeInTheDocument(); // dinero disponible
    expect(screen.getByText("Insumos")).toBeInTheDocument();
    expect(screen.getByText(/pagos al personal pendientes \$ 500,00/)).toBeInTheDocument();
  });

  it("quien no es dueño no ve retiros ni dinero disponible (el servidor manda null)", async () => {
    asStaff(["REPORTES_VER"]);
    resumen.getResult.mockResolvedValue({
      ...result,
      withdrawals_cents: null,
      available_cents: null,
    });
    renderUi(<ResumenPageClient />);
    expect(await screen.findByText("Resultado operativo")).toBeInTheDocument();
    expect(screen.queryByText("Retiros del dueño")).not.toBeInTheDocument();
    expect(screen.queryByText("Dinero disponible")).not.toBeInTheDocument();
  });

  it("un rango de más de 366 días se avisa y no se pide", async () => {
    renderUi(<ResumenPageClient />);
    const desde = await screen.findByLabelText("Desde");
    await userEvent.clear(desde);
    await userEvent.type(desde, "2024-01-01");
    expect(await screen.findByText(/no puede pasar de 366 días/)).toBeInTheDocument();
    expect(resumen.getResult).not.toHaveBeenCalledWith("2024-01-01", expect.anything());
  });
});
