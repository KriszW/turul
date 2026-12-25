package main

import (
	"encoding/json"

	"shop.example/search/index"
)

func run(bus Bus, idx *index.Index) error {
	return bus.Subscribe("orders.placed", func(data []byte) error {
		var event index.OrderPlaced
		if err := json.Unmarshal(data, &event); err != nil {
			return err
		}
		idx.Add(event)
		return nil
	})
}
