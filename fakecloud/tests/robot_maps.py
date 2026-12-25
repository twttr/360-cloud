import base64


def encoded(name):
    return base64.b64encode(name.encode()).decode()


def decoded(name):
    return base64.b64decode(name).decode()


def square(left, top, size=1000):
    return [[left, top], [left + size, top], [left + size, top + size], [left, top + size]]


def robot_map(map_id=1, clean_id="run", extra_corner=False):
    """Two adjoining rooms and a separate one, in the robot's own format."""
    rooms = [(1, "Flur", square(0, 0)), (2, "Bad", square(1000, 0)), (3, "Kammer", square(0, 5000))]
    if extra_corner:
        rooms[2][2].append([-500, 5500])
    return {"mapId": map_id, "cleanId": clean_id, "width": 4, "height": 3, "map": "AAAA",
            "chargeHandlePos": [-28, -277], "chargeHandlePhi": 1564,
            "smartArea": {"mapId": map_id, "activeIds": [], "value": [
                {"id": room_id, "name": encoded(name), "vertexs": vertices}
                for room_id, name, vertices in rooms]}}
