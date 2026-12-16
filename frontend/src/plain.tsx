import React, { createContext, useContext, useEffect, useState } from "react";
import { api, fmt, money, Json } from "./api";

interface PlainContextValue {
  plain: boolean;
  setPlain: (value: boolean) => void;
  today: Json | null;
  refreshToday: () => void;
  accountSize: number;
  riskCash: number;
}

const PlainContext = createContext<PlainContextValue>({
  plain: true,
  setPlain: () => undefined,
  today: null,
  refreshToday: () => undefined,
  accountSize: 100000,
  riskCash: 500,
});

export function PlainProvider({ children }: { children: React.ReactNode }) {
  const [plain, setPlainState] = useState<boolean>(() => {
    try {
      return localStorage.getItem("propdesk_plain") !== "0";
    } catch {
      return true;
    }
  });
  const [today, setToday] = useState<Json | null>(null);

  const refreshToday = () => {
    api
      .get<Json>("/api/today")
      .then(setToday)
      .catch(() => undefined);
  };

  useEffect(() => {
    refreshToday();
    const t = setInterval(refreshToday, 20000);
    return () => clearInterval(t);
  }, []);

  const setPlain = (value: boolean) => {
    setPlainState(value);
    try {
      localStorage.setItem("propdesk_plain", value ? "1" : "0");
    } catch {
      /* private browsing */
    }
  };

  const accountSize = Number(today?.account_size || today?.risk?.account?.initial || 100000);
  const riskCash = Number(today?.one_r_money || accountSize * 0.005);

  return (
    <PlainContext.Provider
      value={{ plain, setPlain, today, refreshToday, accountSize, riskCash }}
    >
      {children}
    </PlainContext.Provider>
  );
}

export function usePlain() {
  return useContext(PlainContext);
}

export function rText(r: number | null | undefined, riskCash: number, digits = 2): string {
  if (r === null || r === undefined || Number.isNaN(Number(r))) return "—";
  const value = Number(r);
  const sign = value > 0 ? "+" : "";
  const dollars = Math.abs(value * riskCash);
  const direction = value >= 0 ? "you earn" : "you lose";
  return `${sign}${fmt(value, digits)}R (${direction} about ${money(dollars)})`;
}

export function rMeaning(r: number | null | undefined, riskCash: number, label = "Average result"): string {
  if (r === null || r === undefined || Number.isNaN(Number(r))) {
    return "No result yet, so there is no dollar meaning.";
  }
  const value = Number(r);
  const dollars = Math.abs(value * riskCash);
  const verb = value >= 0 ? "earn" : "lose";
  return `${label} ${value >= 0 ? "+" : ""}${fmt(value, 2)}R = on average you ${verb} about ${money(dollars)} for every ${money(riskCash)} you risk.`;
}

export function pfMeaning(pf: number | null | undefined): string {
  if (pf === null || pf === undefined || Number.isNaN(Number(pf))) return "No profit factor yet.";
  const value = Number(pf);
  if (!Number.isFinite(value)) {
    return "Profit factor is infinite: there were winning trades and no losing trades.";
  }
  return `Profit factor ${fmt(value, 2)} = for every $1 lost after costs, the system made about $${fmt(value, 2)}.`;
}
