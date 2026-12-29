import { api } from "./client";

export type PersonalModelState = {
  configured: boolean;
  invalid: boolean;
  provider: string;
  model: string;
  providers: { id: string; label: string; endpoint: string }[];
};

const path = "/personal-model";

export async function getPersonalModel() {
  return (await api.get<PersonalModelState>(path)).data;
}

export async function savePersonalModel(provider: string, model: string, key: string) {
  return (await api.put<PersonalModelState>(path, { provider, model, api_key: key })).data;
}

export async function removePersonalModel() {
  return (await api.delete<PersonalModelState>(path)).data;
}
