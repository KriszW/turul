export const bus = {
  async subscribe(topic: string, handler: (event: any) => Promise<void>) {},
  async publish(topic: string, payload: unknown) {},
};
