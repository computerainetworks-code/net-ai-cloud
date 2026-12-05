import ipaddress

def calc_transmission_delay(data_bits: float, link_rate_bps: float) -> dict:
    """يحسب زمن الإرسال (Transmission Delay = L / R) بالثواني والملي ثانية."""
    if link_rate_bps <= 0:
        raise ValueError("معدل الإرسال (link_rate_bps) يجب أن يكون أكبر من صفر.")
    delay_sec = data_bits / link_rate_bps
    return {
        "formula": "d_trans = L / R",
        "data_bits": data_bits,
        "link_rate_bps": link_rate_bps,
        "delay_sec": delay_sec,
        "delay_ms": delay_sec * 1000,
    }

def calc_propagation_delay(distance_m: float, propagation_speed_mps: float) -> dict:
    """يحسب زمن النشر (Propagation Delay = d / s) بناءً على المسافة والسرعة المعطاة."""
    if propagation_speed_mps <= 0:
        raise ValueError("سرعة الانتشار (propagation_speed_mps) يجب أن تكون أكبر من صفر.")
    delay_sec = distance_m / propagation_speed_mps
    return {
        "formula": "d_prop = d / s",
        "distance_m": distance_m,
        "propagation_speed_mps": propagation_speed_mps,
        "delay_sec": delay_sec,
        "delay_ms": delay_sec * 1000,
    }

def calc_sum_delays(*delay_values_sec: float) -> dict:
    """يجمع أزمنة التأخير المعطاة صراحةً في المسألة (بالثواني)."""
    total_sec = sum(delay_values_sec)
    return {
        "formula": "total_delay = sum(given_delays)",
        "components_sec": list(delay_values_sec),
        "total_delay_sec": total_sec,
        "total_delay_ms": total_sec * 1000,
    }

def calc_bdp(bandwidth_bps: float, rtt_sec: float) -> dict:
    """يحسب Bandwidth-Delay Product من معدل النقل و RTT المعطيين."""
    bdp_bits = bandwidth_bps * rtt_sec
    return {
        "formula": "BDP = Bandwidth * RTT",
        "bandwidth_bps": bandwidth_bps,
        "rtt_sec": rtt_sec,
        "bdp_bits": bdp_bits,
        "bdp_bytes": bdp_bits / 8.0,
    }

def calc_subnet_from_cidr(cidr: str) -> dict:
    """يحسب تفاصيل الشبكة من CIDR المعطى في المسألة."""
    net = ipaddress.ip_network(cidr, strict=False)
    total_addresses = net.num_addresses
    if net.version == 4:
        usable_hosts = max(0, total_addresses - 2) if net.prefixlen < 31 else total_addresses
    else:
        usable_hosts = max(0, total_addresses - 1)
    return {
        "cidr": cidr,
        "network": str(net.network_address),
        "netmask": str(net.netmask),
        "broadcast": str(net.broadcast_address) if net.version == 4 else "N/A",
        "total_addresses": total_addresses,
        "usable_hosts": usable_hosts,
    }

def format_result(data: dict) -> str:
    return "\n".join(f"{k}: {v}" for k, v in data.items())
