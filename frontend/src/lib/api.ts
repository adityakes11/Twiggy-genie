export type Diet = "veg" | "jain" | "eggetarian" | "nonveg";

export interface Profile {
  id: number;
  email: string;
  address: string | null;
  city: string;
  latitude: number | null;
  longitude: number | null;
  diet: Diet;
  allergens: string[];
  default_budget: number;
}

export interface Cart {
  id: number | null;
  restaurant_id: string | null;
  restaurant_name: string | null;
  status: string;
  items: Array<{
    dish: { id: string; name: string; price: number };
    quantity: number;
    line_total: number;
  }>;
  total: number;
}

export interface Order {
  id: number;
  restaurant_id: string;
  status: string;
  total: number;
  created_at: string;
  items: Array<{
    dish_id: string;
    dish_name: string;
    unit_price: number;
    quantity: number;
    line_total: number;
  }>;
}

export interface OrderPreview {
  confirmation_id: string;
  expires_at: string;
  requires_additional_confirmation: boolean;
  cart: Cart;
}

export interface StreamEvent {
  event: string;
  data: Record<string, unknown>;
}

export class ApiError extends Error {
  constructor(
    message: string,
    readonly status: number,
  ) {
    super(message);
    this.name = "ApiError";
  }
}

export async function apiRequest<T>(
  path: string,
  token: string,
  init: RequestInit = {},
): Promise<T> {
  const headers = new Headers(init.headers);
  headers.set("Authorization", `Bearer ${token}`);
  if (init.body && !headers.has("Content-Type")) {
    headers.set("Content-Type", "application/json");
  }

  const response = await fetch(path, { ...init, headers });
  if (!response.ok) {
    const body: unknown = await response.json().catch(() => null);
    const detail =
      typeof body === "object" && body !== null && "detail" in body
        ? (body as { detail?: unknown }).detail
        : undefined;
    const message =
      typeof detail === "string"
        ? detail
        : `Request failed with status ${response.status}`;
    throw new ApiError(message, response.status);
  }
  return (await response.json()) as T;
}

export async function streamGenieReply(
  token: string,
  conversationId: string | null,
  message: string,
  onEvent: (event: StreamEvent) => void,
): Promise<void> {
  const response = await fetch("/api/genie/chat", {
    method: "POST",
    headers: {
      Authorization: `Bearer ${token}`,
      "Content-Type": "application/json",
      Accept: "text/event-stream",
    },
    body: JSON.stringify({
      conversation_id: conversationId,
      message,
    }),
  });

  if (!response.ok) {
    const body: unknown = await response.json().catch(() => null);
    const detail =
      typeof body === "object" && body !== null && "detail" in body
        ? (body as { detail?: unknown }).detail
        : undefined;
    throw new ApiError(
      typeof detail === "string"
        ? detail
        : `Genie request failed with status ${response.status}`,
      response.status,
    );
  }
  if (!response.body) {
    throw new Error("Genie returned an empty stream.");
  }

  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";

  const dispatch = (block: string) => {
    let event = "message";
    const data: string[] = [];
    for (const line of block.split(/\r?\n/)) {
      if (line.startsWith("event:")) event = line.slice(6).trim();
      if (line.startsWith("data:")) data.push(line.slice(5).trim());
    }
    if (data.length) {
      onEvent({ event, data: JSON.parse(data.join("\n")) as Record<string, unknown> });
    }
  };

  try {
    while (true) {
      const { value, done } = await reader.read();
      buffer += decoder.decode(value, { stream: !done });
      const blocks = buffer.split(/\r?\n\r?\n/);
      buffer = blocks.pop() ?? "";
      for (const block of blocks) {
        if (block.trim()) dispatch(block);
      }
      if (done) break;
    }
    if (buffer.trim()) dispatch(buffer);
  } finally {
    reader.releaseLock();
  }
}

export function errorMessage(error: unknown): string {
  if (error instanceof ApiError && error.status === 429) {
    return "Genie is rate limited right now. Please wait a moment and try again.";
  }
  return error instanceof Error ? error.message : "Something went wrong.";
}
