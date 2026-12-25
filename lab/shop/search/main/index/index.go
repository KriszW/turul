package index

import "sync"

type OrderPlaced struct {
	OrderID    string `json:"orderId"`
	TotalCents int64  `json:"totalCents"`
}

type Index struct {
	mu    sync.Mutex
	items map[string]int64
}

func (i *Index) Add(event OrderPlaced) {
	i.mu.Lock()
	defer i.mu.Unlock()
	i.items[event.OrderID] = event.TotalCents
}
