import ipaddress
import heapq
from typing import Dict, List, Tuple, Any

def calculate_subnet(ip_cidr: str) -> Dict[str, Any]:
    """حساب تفاصيل الشبكة الفرعية (Subnetting / CIDR) بدقة."""
    try:
        network = ipaddress.ip_network(ip_cidr, strict=False)
        hosts = list(network.hosts())
        return {
            "input": ip_cidr,
            "network_address": str(network.network_address),
            "broadcast_address": str(network.broadcast_address),
            "subnet_mask": str(network.netmask),
            "wildcard_mask": str(network.hostmask),
            "prefix_length": network.prefixlen,
            "total_addresses": network.num_addresses,
            "usable_hosts_count": len(hosts),
            "first_usable_host": str(hosts[0]) if hosts else "N/A",
            "last_usable_host": str(hosts[-1]) if hosts else "N/A",
        }
    except Exception as e:
        return {"error": str(e)}

def calculate_delays(
    packet_size_bits: float,
    bandwidth_bps: float,
    distance_meters: float,
    propagation_speed_mps: float = 2e8,
    processing_delay_s: float = 0.0,
    queuing_delay_s: float = 0.0
) -> Dict[str, float]:
    """حساب Transmission, Propagation, and Total Nodal Delay."""
    d_trans = packet_size_bits / bandwidth_bps
    d_prop = distance_meters / propagation_speed_mps
    d_total = d_trans + d_prop + processing_delay_s + queuing_delay_s
    return {
        "transmission_delay_s": d_trans,
        "transmission_delay_ms": d_trans * 1000,
        "propagation_delay_s": d_prop,
        "propagation_delay_ms": d_prop * 1000,
        "processing_delay_ms": processing_delay_s * 1000,
        "queuing_delay_ms": queuing_delay_s * 1000,
        "total_delay_ms": d_total * 1000
    }

def _xor(a: str, b: str) -> str:
    return ''.join('0' if i == j else '1' for i, j in zip(a[1:], b[1:]))

def calculate_crc(data_bits: str, generator_bits: str) -> Dict[str, str]:
    """حساب باقي القسمة CRC (Remainder) والإطار المرسل (Transmitted Frame)."""
    l_gen = len(generator_bits)
    appended_data = data_bits + '0' * (l_gen - 1)
    tmp = appended_data[:l_gen]
    pick = l_gen

    while pick < len(appended_data):
        if tmp[0] == '1':
            tmp = _xor(generator_bits, tmp) + appended_data[pick]
        else:
            tmp = _xor('0' * pick, tmp) + appended_data[pick]
        pick += 1

    if tmp[0] == '1':
        tmp = _xor(generator_bits, tmp)
    else:
        tmp = _xor('0' * pick, tmp)

    remainder = tmp
    return {
        "data_bits": data_bits,
        "generator": generator_bits,
        "crc_remainder": remainder,
        "transmitted_frame": data_bits + remainder
    }

def dijkstra_shortest_path(graph: Dict[str, List[Tuple[str, float]]], start: str, end: str) -> Dict[str, Any]:
    """خوارزمية Dijkstra لإيجاد أقصر مسار وتكلفة في شبكة توجيه."""
    queue = [(0, start, [])]
    visited = set()
    min_dist = {start: 0}

    while queue:
        (cost, node, path) = heapq.heappop(queue)
        if node in visited:
            continue
        visited.add(node)
        path = path + [node]
        if node == end:
            return {"start": start, "end": end, "total_cost": cost, "path": path}

        for neighbor, weight in graph.get(node, []):
            if neighbor not in visited:
                old_cost = min_dist.get(neighbor, float('inf'))
                new_cost = cost + weight
                if new_cost < old_cost:
                    min_dist[neighbor] = new_cost
                    heapq.heappush(queue, (new_cost, neighbor, path))

    return {"error": f"No path found from {start} to {end}"}
