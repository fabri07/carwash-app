import { api } from "@/lib/api";
import type {
  Employee,
  EmployeeBody,
  EmployeesPage,
  EmployeeUpdateBody,
  PayBody,
  StaffPayment,
  StaffPaymentBody,
  StaffPaymentsPage,
  StaffPaymentStatus,
} from "./types";

type Page = { limit: number; offset: number };
const withKey = (key: string) => ({ headers: { "Idempotency-Key": key } });

export async function listEmployees(includeInactive: boolean, page: Page): Promise<EmployeesPage> {
  return (
    await api.get<EmployeesPage>("/employees", {
      params: { include_inactive: includeInactive, ...page },
    })
  ).data;
}

export async function createEmployee(body: EmployeeBody, key: string): Promise<Employee> {
  return (await api.post<Employee>("/employees", body, withKey(key))).data;
}

export async function updateEmployee(id: string, body: EmployeeUpdateBody): Promise<Employee> {
  return (await api.patch<Employee>(`/employees/${id}`, body)).data;
}

export async function deactivateEmployee(id: string): Promise<Employee> {
  return (await api.post<Employee>(`/employees/${id}/deactivate`)).data;
}

export async function listStaffPayments(
  status: StaffPaymentStatus | "",
  page: Page,
): Promise<StaffPaymentsPage> {
  return (
    await api.get<StaffPaymentsPage>("/employee-payments", {
      params: { ...(status ? { status } : {}), ...page },
    })
  ).data;
}

export async function createStaffPayment(
  body: StaffPaymentBody,
  key: string,
): Promise<StaffPayment> {
  return (await api.post<StaffPayment>("/employee-payments", body, withKey(key))).data;
}

export async function payStaffPayment(
  id: string,
  body: PayBody,
  key: string,
): Promise<StaffPayment> {
  return (await api.post<StaffPayment>(`/employee-payments/${id}/pay`, body, withKey(key))).data;
}

export async function voidStaffPayment(id: string, reason: string): Promise<StaffPayment> {
  return (await api.post<StaffPayment>(`/employee-payments/${id}/void`, { reason })).data;
}
