export type Headers = Record<string, string | string[] | undefined>;
export interface Visitor { start: number; used: number; paid: number; seen: number; per: number }
export interface Store {
  get(key: string): Visitor | undefined | null | Promise<Visitor | undefined | null>;
  set(key: string, value: Visitor): unknown;
}
export interface Options {
  /** Free calls for each visitor in each period. Default 20. */
  free?: number;
  /** The period, in seconds. Default 86400. */
  per?: number;
  /** Calls given for one payment. Default 20. */
  calls?: number;
  /** Default: PWP_MERCHANT in the environment. */
  merchant?: string;
  /** Default: PWP_MERCHANT_KEY in the environment. */
  key?: string;
  store?: Store;
  caller?: (headers: any, peer?: string | null) => string;
  skip?: ((headers: any) => boolean) | null;
  base?: string;
}
type FetchHandler = (request: Request, ...rest: any[]) => Response | Promise<Response>;
type Middleware = (req: any, res: any, next: (err?: unknown) => void) => unknown;

export function address(headers: Headers, peer?: string | null): string;
export function fromABrowser(headers: Headers): boolean;
export function setup(name: string, options?: { price?: number; label?: string; url?: string; env?: string; base?: string }): Promise<string>;
export class Quota {
  constructor(options?: Options);
  take(who: string, purse?: string): Promise<{ ok: boolean; left: number; paid: number; reset: number }>;
  redeem(who: string, voucher: string): Promise<"VALID" | "REFUSED" | "UNREACHABLE">;
  check(headers: Headers, peer?: string | null, path?: string): Promise<{ status: number; body: any; headers: Record<string, string> }>;
  answered(headers: Headers, peer: string | null | undefined, sent: unknown): Promise<{ status: number; body: { ok: boolean; message: string } }>;
  express(): Middleware;
  fetch(handler: FetchHandler, options?: { paths?: string[] }): (request: Request, ...rest: any[]) => Promise<Response>;
  mcp(options?: { tools?: string[] | null }): Middleware;
  mcpFetch(handler: FetchHandler, options?: { path?: string; tools?: string[] | null }): (request: Request, ...rest: any[]) => Promise<Response>;
  answerTool(z: any): [name: string, config: { title: string; description: string; inputSchema: any }, handler: () => Promise<any>];
}
