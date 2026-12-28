import { useQuery } from "@tanstack/react-query";
import { useEffect, useRef } from "react";
import { api, SignedOut, Unavailable } from "../api/client";
import { t } from "../i18n";
import { useDark } from "../shell/dark";
import { Waiting } from "../shell/states";
import { ReadNotice } from "../threads/ReadNotice";
import { draw, type Described } from "./reader";

async function described(): Promise<Described> {
  const { data, response } = await api.GET("/v1/contract").catch(() => { throw new Unavailable(); });
  if (response.status === 401) throw new SignedOut();
  if (!data) throw new Unavailable();
  return data as Described;
}

/** Nora's API as her contract document describes it, for everyone signed in (docs/design/api/conventions.md, Versions). */
export default function ApiPage() {
  // It changes with a release alone, and drawing it anew would close what somebody opened.
  const { data, error } = useQuery({ queryKey: ["contract"], queryFn: described, staleTime: Infinity });
  const box = useRef<HTMLDivElement>(null), dark = useDark();
  useEffect(() => (data ? draw(box.current!, data) : undefined), [data]);
  useEffect(() => {
    document.documentElement.classList.toggle("dark-mode", dark);
    return () => document.documentElement.classList.remove("dark-mode");
  }, [dark]);
  return (
    <div className="in wide">
      <div className="top">
        <div>
          <h1>{t("api.title")}</h1>
          <p className="soft">{t("api.lede")}</p>
        </div>
      </div>
      {!data && <ReadNotice error={error} what={t("read.contract")} />}
      {!data && !error && <Waiting what={t("read.contract")} many={6} />}
      {data && <h2 className="sr">{t("api.groups")}</h2>}
      <div ref={box} lang="en" />
    </div>
  );
}
