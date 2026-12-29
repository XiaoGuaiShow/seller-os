import { api } from "./client";

export type Account = {
  id: number;
  username: string;
  status: string;
  host_admin: boolean;
  permissions: string[];
};
export type Permissions = { modules: Record<string, string>; accounts: Account[] };

export async function loadPermissions(): Promise<Permissions> {
  return (await api.get<Permissions>("/auth/permissions")).data;
}

export async function savePermissions(account: Account, permissions: string[]) {
  await api.put("/auth/permissions/" + account.id, { previous: account.permissions, permissions });
}
