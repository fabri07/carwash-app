import { render, screen } from "@testing-library/react";

import { JobTimeline, eventLabel } from "@/features/operacion/JobTimeline";
import type { JobEvent } from "@/features/operacion/types";

const events: { data: { pages: { items: Partial<JobEvent>[] }[] } } = { data: { pages: [] } };
jest.mock("@/features/operacion/queries", () => ({
  useJobEvents: () => ({
    isLoading: false,
    isError: false,
    hasNextPage: false,
    isFetchingNextPage: false,
    fetchNextPage: jest.fn(),
    data: events.data,
  }),
}));

function evento(extra: Partial<JobEvent>): JobEvent {
  return {
    id: "e",
    event_type: "PAYMENT_RECORDED",
    occurred_at: "2026-12-02T18:00:00Z",
    metadata: {},
    ...extra,
  } as JobEvent;
}

describe("línea de tiempo: cobro y propina", () => {
  it("un cobro dice «Cobro registrado» y una propina «Propina registrada»", () => {
    expect(eventLabel(evento({ metadata: { kind: "SALDO" } }))).toBe("Cobro registrado");
    expect(eventLabel(evento({ metadata: { kind: "PROPINA" } }))).toBe("Propina registrada");
  });

  it("sin metadata.kind cae al texto genérico y otros eventos no cambian", () => {
    expect(eventLabel(evento({ metadata: {} }))).toBe("Cobro registrado");
    expect(eventLabel(evento({ event_type: "JOB_STARTED", metadata: { kind: "PROPINA" } }))).toBe(
      "Se inició",
    );
  });

  it("muestra los dos eventos con textos distintos", () => {
    events.data = {
      pages: [
        {
          items: [
            evento({ id: "1", metadata: { kind: "SALDO", amount_cents: 2000000 } }),
            evento({ id: "2", metadata: { kind: "PROPINA", amount_cents: 200000 } }),
          ],
        },
      ],
    };
    render(<JobTimeline jobId="j" timeZone="America/Argentina/Cordoba" />);
    expect(screen.getByText("Cobro registrado")).toBeInTheDocument();
    expect(screen.getByText("Propina registrada")).toBeInTheDocument();
  });
});

describe("línea de tiempo: motivo", () => {
  it("muestra el motivo cuando el evento lo trae", () => {
    events.data = {
      pages: [
        {
          items: [
            evento({ id: "a", event_type: "REWARD_REMOVED", metadata: { reason: "por error" } }),
          ],
        },
      ],
    };
    render(<JobTimeline jobId="j" timeZone="America/Argentina/Buenos_Aires" />);
    expect(screen.getByText("Motivo: por error")).toBeInTheDocument();
  });
});
