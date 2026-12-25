const base = process.env.ORDERS_URL ?? "";

export async function loadOrder(id: string): Promise<unknown> {
  const response = await fetch(`${base}/orders/${id}`);
  return response.json();
}

export async function placeOrder(order: unknown): Promise<Response> {
  return fetch(`${base}/orders`, { method: "POST", body: JSON.stringify(order) });
}
