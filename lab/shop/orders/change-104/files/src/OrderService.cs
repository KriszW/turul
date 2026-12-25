using Shop.Orders.Contracts;

namespace Shop.Orders;

public class OrderService
{
    private readonly OrderStore _store;
    private readonly IMessageBus _bus;

    public OrderService(OrderStore store, IMessageBus bus)
    {
        _store = store;
        _bus = bus;
    }

    public async Task<string> PlaceAsync(PlaceOrder request, CancellationToken cancellation)
    {
        var id = await _store.InsertAsync(request.CustomerId, request.TotalCents);
        var gateway = Environment.GetEnvironmentVariable("PAYMENTS_URL");
        await _store.ChargeAsync(gateway, id);
        await _bus.PublishAsync(
            Topics.OrderPlaced,
            new OrderPlaced(id, request.CustomerId, request.TotalCents));
        return id;
    }

    public Task<Order> FindAsync(string id)
    {
        return _store.FindAsync(id);
    }

    public async Task CancelAsync(string id)
    {
        await _store.SetStatusAsync(id, "cancelled");
    }
}
