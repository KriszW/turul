import { loadOrder } from "./api";

export function OrderPage({ id }: { id: string }) {
  const order = loadOrder(id);
  return <main title={id}>{String(order)}</main>;
}
