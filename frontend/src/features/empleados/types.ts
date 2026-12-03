import type { components } from "@/types/api.generated";

type Schemas = components["schemas"];

export type Employee = Schemas["EmployeeResponse"];
export type EmployeeBody = Schemas["EmployeeBody"];
export type EmployeeUpdateBody = Schemas["EmployeeUpdateBody"];
export type EmployeesPage = Schemas["PaginatedResponse_EmployeeResponse_"];
export type StaffPayment = Schemas["StaffPaymentResponse"];
export type StaffPaymentBody = Schemas["StaffPaymentBody"];
export type StaffPaymentsPage = Schemas["PaginatedResponse_StaffPaymentResponse_"];
export type StaffPaymentStatus = Schemas["StaffPaymentStatus"];
export type StaffPaymentModality = Schemas["StaffPaymentModality"];
export type PayBody = Schemas["PayBody"];
