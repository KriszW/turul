using Microsoft.AspNetCore.Authorization;
using Microsoft.AspNetCore.Mvc;
using Shop.Orders.Contracts;

namespace Shop.Orders;

[ApiController]
[Route("orders")]
public class OrdersController : ControllerBase
{
    private readonly OrderService _orders;

    public OrdersController(OrderService orders)
    {
        _orders = orders;
    }

    [HttpPost]
    [Authorize]
    public async Task<IActionResult> Place(PlaceOrder request, CancellationToken cancellation)
    {
        var id = await _orders.PlaceAsync(request, cancellation);
        return Created($"/orders/{id}", id);
    }

    [HttpGet("{id}")]
    [Authorize]
    public async Task<IActionResult> Get(string id)
    {
        return Ok(await _orders.FindAsync(id));
    }

    [HttpPost("{id}/cancel")]
    [Authorize]
    public async Task<IActionResult> Cancel(string id)
    {
        await _orders.CancelAsync(id);
        return NoContent();
    }
}
