"use client";

import { useState } from "react";
import axios from "axios";
import { Search } from "lucide-react";

import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { genericMessage } from "@/lib/errors";
import { customerPhone, formatPlate, vehicleLabel } from "./format";
import { lookupVehicle } from "./service";
import type { CustomerCard, VehicleLookup } from "./types";

interface Props {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  customer: CustomerCard;
  onLink: (vehicleId: string, isPrimary: boolean) => Promise<void>;
}

/**
 * Vincula un auto que ya existe: se busca por patente (`GET /vehicles/lookup`) y se confirma. No
 * crea autos: nacen al ingresar un lavado.
 */
export function LinkVehicleDialog({ open, onOpenChange, customer, onLink }: Props) {
  const [plate, setPlate] = useState("");
  const [found, setFound] = useState<VehicleLookup | null>(null);
  const [message, setMessage] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [primary, setPrimary] = useState(customer.vehicles.length === 0);

  function reset() {
    setPlate("");
    setFound(null);
    setMessage(null);
    setPrimary(customer.vehicles.length === 0);
  }

  async function search(e: React.FormEvent) {
    e.preventDefault();
    const value = plate.trim();
    if (!value) return;
    setBusy(true);
    setMessage(null);
    setFound(null);
    try {
      setFound(await lookupVehicle(value));
    } catch (err) {
      setMessage(
        axios.isAxiosError(err) && err.response?.status === 404
          ? "No hay ningún auto con esa patente. Los autos se cargan al ingresar un lavado."
          : genericMessage(err),
      );
    } finally {
      setBusy(false);
    }
  }

  const alreadyLinked = found ? customer.vehicles.some((v) => v.id === found.vehicle.id) : false;
  const others = found ? found.customers.filter((c) => c.id !== customer.id) : [];

  async function confirm() {
    if (!found) return;
    setBusy(true);
    setMessage(null);
    try {
      await onLink(found.vehicle.id, primary);
      reset();
    } catch (err) {
      setMessage(err instanceof Error ? err.message : "Ocurrió un error inesperado.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <Dialog
      open={open}
      onOpenChange={(next) => {
        if (!next) reset();
        onOpenChange(next);
      }}
    >
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Vincular un auto</DialogTitle>
          <DialogDescription>
            Buscá el auto por su patente para sumarlo a {customer.name}.
          </DialogDescription>
        </DialogHeader>

        <form onSubmit={search} className="space-y-2">
          <Label htmlFor="link-plate">Patente</Label>
          <div className="flex gap-2">
            <Input
              id="link-plate"
              value={plate}
              onChange={(e) => setPlate(e.target.value)}
              placeholder="AB123CD"
              autoCapitalize="characters"
              autoComplete="off"
            />
            <Button type="submit" variant="outline" disabled={busy || !plate.trim()}>
              <Search aria-hidden="true" />
              Buscar
            </Button>
          </div>
        </form>

        {message && (
          <p role="alert" className="text-sm font-medium text-destructive">
            {message}
          </p>
        )}

        {found && (
          <div className="space-y-3 rounded-lg border bg-card p-3">
            <div>
              <p className="font-mono text-base font-semibold">
                {formatPlate(found.vehicle.plate)}
              </p>
              <p className="text-sm text-muted-foreground">
                {vehicleLabel(found.vehicle) || "Sin marca ni modelo cargados"}
              </p>
            </div>
            {others.length > 0 && (
              <p className="text-sm">
                Ya está vinculado a:{" "}
                {others
                  .map((c) => [c.name, customerPhone(c)].filter(Boolean).join(" · "))
                  .join(", ")}
                .
              </p>
            )}
            {alreadyLinked ? (
              <p className="text-sm text-muted-foreground">
                Este auto ya está vinculado a {customer.name}.
              </p>
            ) : (
              <>
                <label className="flex min-h-touch items-center gap-3 text-sm">
                  <input
                    type="checkbox"
                    className="h-5 w-5"
                    checked={primary}
                    onChange={(e) => setPrimary(e.target.checked)}
                  />
                  Es el auto principal
                </label>
                <Button type="button" className="w-full" disabled={busy} onClick={confirm}>
                  Vincular a {customer.name}
                </Button>
              </>
            )}
          </div>
        )}
      </DialogContent>
    </Dialog>
  );
}
