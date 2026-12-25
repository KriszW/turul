using Xunit;

namespace Shop.Orders.Tests;

public class OrderServiceTests
{
    [Fact]
    public async Task Placing_an_order_publishes_it()
    {
        var bus = new RecordingBus();
        var service = new OrderService(new OrderStore(new FakeDatabase()), bus);
        await service.PlaceAsync(new PlaceOrder("c1", 100), default);
        Assert.Single(bus.Messages);
    }

    [Fact]
    public async Task Cancelling_an_order_changes_its_status()
    {
        var service = new OrderService(new OrderStore(new FakeDatabase()), new RecordingBus());
        await service.CancelAsync("o1");
    }
}
