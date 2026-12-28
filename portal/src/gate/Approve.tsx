import { Link } from "@tanstack/react-router";
import { useState } from "react";
import emblem from "../../../assets/nora-emblem.svg";
import { t } from "../i18n";

/** A person lets a client of theirs, such as the command line, act for them. */
export function Approve() {
  const [answer, setAnswer] = useState<"approved" | "denied" | null>(null);
  const [proving, setProving] = useState(false);
  return (
    <main className="gate">
      <div className="box">
        <div className="mark"><img src={emblem} alt="" /><span>NORA</span></div>
        {answer ? (
          <h1 className="swap" style={{ fontSize: 22 }}>{t(answer === "approved" ? "approve.done" : "approve.denied")}</h1>
        ) : (
          <>
            <h1 style={{ fontSize: 22 }}>{t("approve.title", { client: t("sample.client") })}</h1>
            <p className="soft">{t("approve.lede")}</p>
            <ul className="list">
              <li><div className="li"><div><b>{t("approve.graph")}</b><div className="small soft">{t("approve.graphNote")}</div></div></div></li>
              <li><div className="li"><div><b>{t("approve.documents")}</b><div className="small soft">{t("approve.documentsNote")}</div></div></div></li>
            </ul>
            <p>{t("approve.code")}</p>
            <p className="code mono">WDJB-MJHT</p>
            {proving ? (
              <button className="b pri" onClick={() => setAnswer("approved")}>{t("approve.prove")}</button>
            ) : (
              <button className="b pri" onClick={() => setProving(true)}>{t("approve.yes")}</button>
            )}
            <button className="b" onClick={() => setAnswer("denied")}>{t("approve.no")}</button>
          </>
        )}
        <p className="small soft" style={{ textAlign: "center" }}><Link to="/">{t("approve.back")}</Link></p>
      </div>
    </main>
  );
}
