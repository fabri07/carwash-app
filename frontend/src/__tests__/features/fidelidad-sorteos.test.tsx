import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import axios from "axios";

import { RafflesTab } from "@/features/fidelidad/RafflesTab";
import * as service from "@/features/fidelidad/service";
import type { Raffle } from "@/features/fidelidad/types";

jest.mock("@/features/fidelidad/service");
jest.mock("@/services/catalog.service", () => ({
  servicesApi: {
    list: jest.fn().mockResolvedValue({ items: [{ id: "s1", name: "Lavado" }], total: 1 }),
  },
}));

const api = jest.mocked(service);

const raffle: Raffle = {
  id: "r1",
  name: "Sorteo de septiembre",
  date_from: "2026-09-01",
  date_to: "2026-09-30",
  min_visits: 2,
  reward_days: null,
  reward_kind: "TEXTO",
  reward_value: null,
  reward_service_id: null,
  reward_text: "Una aspiradora",
  drawn_at: null,
  winner_name: null,
  reward_code: null,
};
const page = <T,>(items: T[]) => ({ items, total: items.length, limit: 25, offset: 0 });

function renderTab(today = "2026-10-01") {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={qc}>
      <RafflesTab today={today} />
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  jest.clearAllMocks();
  api.listRaffles.mockResolvedValue(page([raffle]));
  api.listParticipants.mockResolvedValue(
    page([{ customer_id: "c1", name: "Cliente Demo", visits: 3 }]),
  );
});

it("crea un sorteo y cada campo viaja en el pedido", async () => {
  api.createRaffle.mockResolvedValue(raffle);
  renderTab();
  await userEvent.click(screen.getByRole("button", { name: "Nuevo sorteo" }));
  await userEvent.type(screen.getByLabelText("Nombre"), "Rifa");
  await userEvent.type(screen.getByLabelText("Desde"), "2026-10-01");
  await userEvent.type(screen.getByLabelText("Hasta"), "2026-10-31");
  await userEvent.type(screen.getByLabelText("Visitas pagas mínimas"), "3");
  await userEvent.selectOptions(screen.getByLabelText("Premio"), "TEXTO");
  await userEvent.type(screen.getByLabelText("Premio escrito"), "Una gorra");
  await userEvent.type(screen.getByLabelText("El premio vence a los (días)"), "30");
  await userEvent.click(screen.getByRole("button", { name: "Crear sorteo" }));
  await waitFor(() =>
    expect(api.createRaffle).toHaveBeenCalledWith(
      {
        name: "Rifa",
        date_from: "2026-10-01",
        date_to: "2026-10-31",
        min_visits: 3,
        reward_days: 30,
        reward_kind: "TEXTO",
        reward_value: null,
        reward_service_id: null,
        reward_text: "Una gorra",
      },
      expect.any(String),
    ),
  );
});

it("no deja crear con las fechas al revés", async () => {
  renderTab();
  await userEvent.click(screen.getByRole("button", { name: "Nuevo sorteo" }));
  await userEvent.type(screen.getByLabelText("Desde"), "2026-10-31");
  await userEvent.type(screen.getByLabelText("Hasta"), "2026-10-01");
  await userEvent.click(screen.getByRole("button", { name: "Crear sorteo" }));
  expect(await screen.findByText("No puede ser antes del «Desde»")).toBeInTheDocument();
  expect(api.createRaffle).not.toHaveBeenCalled();
});

it.each([
  ["2026-10-01", "2027-10-02", "El período puede tener hasta un año"],
  ["1026-10-01", "1026-10-31", "Revisá el año"],
])("explica un período imposible (%s a %s)", async (desde, hasta, mensaje) => {
  renderTab();
  await userEvent.click(screen.getByRole("button", { name: "Nuevo sorteo" }));
  await userEvent.type(screen.getByLabelText("Desde"), desde);
  await userEvent.type(screen.getByLabelText("Hasta"), hasta);
  await userEvent.click(screen.getByRole("button", { name: "Crear sorteo" }));
  expect((await screen.findAllByText(mensaje)).length).toBeGreaterThan(0);
  expect(api.createRaffle).not.toHaveBeenCalled();
});

it("sortea solo después de confirmar", async () => {
  api.drawRaffle.mockResolvedValue(raffle);
  renderTab();
  await userEvent.click(
    await screen.findByRole("button", { name: "Sortear Sorteo de septiembre" }),
  );
  expect(api.drawRaffle).not.toHaveBeenCalled();
  await userEvent.click(screen.getByRole("button", { name: "Sortear ahora" }));
  await waitFor(() => expect(api.drawRaffle).toHaveBeenCalledWith("r1", expect.any(String)));
});

it("si el sorteo falla muestra el motivo y relee la lista", async () => {
  api.drawRaffle.mockRejectedValue(
    new axios.AxiosError("x", undefined, undefined, undefined, {
      status: 422,
      data: { detail: { code: "VALIDATION_ERROR", message: "the raffle was already drawn" } },
    } as never),
  );
  renderTab();
  await userEvent.click(
    await screen.findByRole("button", { name: "Sortear Sorteo de septiembre" }),
  );
  await userEvent.click(screen.getByRole("button", { name: "Sortear ahora" }));
  expect(await screen.findByText("Ese sorteo ya se hizo.")).toBeInTheDocument();
  await waitFor(() => expect(api.listRaffles).toHaveBeenCalledTimes(2));
});

it("antes de que termine el período no ofrece sortear", async () => {
  renderTab("2026-09-30");
  expect(
    await screen.findByRole("button", { name: "Sortear Sorteo de septiembre" }),
  ).toBeDisabled();
  expect(screen.getByText(/a partir del 01\/10\/2026/)).toBeInTheDocument();
});

it("ya sorteado: muestra ganador y código, sin sortear ni eliminar", async () => {
  api.listRaffles.mockResolvedValue(
    page([
      {
        ...raffle,
        drawn_at: "2026-10-01T12:00:00Z",
        winner_name: "Cliente Demo",
        reward_code: "P-ABC234",
      },
    ]),
  );
  renderTab();
  expect(await screen.findByText(/Ganó Cliente Demo/)).toBeInTheDocument();
  expect(screen.getByText("P-ABC234")).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: /^Sortear/ })).toBeNull();
  expect(screen.queryByRole("button", { name: /^Eliminar/ })).toBeNull();
});

it("muestra quiénes participan", async () => {
  renderTab();
  await userEvent.click(
    await screen.findByRole("button", { name: "Participantes de Sorteo de septiembre" }),
  );
  expect(await screen.findByText("Cliente Demo")).toBeInTheDocument();
  expect(screen.getByText("3 visitas pagas")).toBeInTheDocument();
});

it("elimina con confirmación", async () => {
  api.deleteRaffle.mockResolvedValue();
  renderTab();
  await userEvent.click(
    await screen.findByRole("button", { name: "Eliminar Sorteo de septiembre" }),
  );
  await userEvent.click(screen.getByRole("button", { name: "Eliminar sorteo" }));
  await waitFor(() => expect(api.deleteRaffle).toHaveBeenCalledWith("r1"));
});
