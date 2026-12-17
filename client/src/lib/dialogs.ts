import { createContext, useContext } from "react";

export type ConfirmOptions = { title?: string; message: React.ReactNode; confirmText?: string; cancelText?: string; danger?: boolean; icon?: string };
export type PromptOptions = { title: string; message?: string; defaultValue?: string; password?: boolean };
export type Dialogs = {
  confirm: (options: ConfirmOptions) => Promise<boolean>;
  prompt: (options: PromptOptions) => Promise<string | null>;
  notify: (message: string) => void;
};

export const ConfirmContext = createContext<Dialogs | null>(null);

export function useDialogs() {
  const dialogs = useContext(ConfirmContext);
  if (!dialogs) throw new Error("Missing ConfirmProvider");
  return dialogs;
}

export function useConfirm() {
  return useDialogs().confirm;
}
