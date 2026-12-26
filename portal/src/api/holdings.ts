// What Nora holds, by the route that serves it: its shape a stretch of time at a go, and its words by name.
import { api, read, type Schemas } from "./client";

export type Holding = Schemas["Holding"];
export type HoldingKind = Holding["kind"];
export type HoldingLine = Schemas["HoldingLine"];
export type Holdings = Schemas["PagePayload_Holding_"];
/** One row alone, with the unit it is of and the address of its thread where it has one. */
export type HoldingWhole = Schemas["HoldingDetail"];
/** A stretch of time, after `since` and up to `until`, or whatever is still open, however old. */
export type HoldingsAsked = { unit: string; cursor: string | null; limit: number } & ({ since: string; until?: string } | { open: true });

/** The most lines that a row is sent with. One that has as many may have more. */
export const LINES = 64;
/** The most lines that all rows of one answer are sent with together. */
export const LINES_IN_ALL = 8_000;

export const holdings = ({ cursor, ...asked }: HoldingsAsked, signal?: AbortSignal) => read(api.GET("/v1/graph/holdings", { params: { query: { ...asked, ...(cursor && { cursor }) } }, ...(signal && { signal }) }));
/** At most 50 rows by name, with their words. One that may not be seen is missing, like one that never was. */
export const holdingWords = (unit: string, ids: string[], signal?: AbortSignal) => read(api.GET("/v1/graph/holdings", { params: { query: { unit, ids: ids.join() } }, ...(signal && { signal }) }));
export const holding = (id: string, signal?: AbortSignal) => read(api.GET("/v1/graph/holdings/{id}", { params: { path: { id } }, ...(signal && { signal }) }));
