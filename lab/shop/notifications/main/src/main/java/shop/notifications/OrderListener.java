package shop.notifications;

import org.springframework.kafka.annotation.KafkaListener;

public class OrderListener {
    private final Mailer mailer;

    public OrderListener(Mailer mailer) {
        this.mailer = mailer;
    }

    @KafkaListener(topics = "orders.placed")
    public void onOrder(OrderPlaced event) {
        mailer.confirm(event.customerId(), event.orderId());
    }
}
