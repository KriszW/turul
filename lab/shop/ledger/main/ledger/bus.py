class Bus:
    def subscribe(self, topic: str):
        return lambda handler: handler


bus = Bus()
