"""Command bodies derived offline from the exact-model appliance codecs."""

# BLE state and catalog mappings contain heterogeneous protocol values.
# ruff: file-ignore[ambiguous-unicode-character-string]

# BLE state and catalog mappings contain heterogeneous protocol values.

from typing import Any

CATALOG: dict[str, dict[str, Any]] = {
    "e3": {
        "power": {
            "platform": "switch",
            "name": "电源",
            "commands": {"off": "0201", "on": "0101"},
        },
        "cold_water_master": {
            "platform": "switch",
            "name": "单次零冷水",
            "commands": {"off": "1412", "on": "141201"},
        },
        "continuous_cold_water": {
            "platform": "switch",
            "name": "持续零冷水",
            "commands": {
                "off": "060100000000000000",
                "on": "0601ff2b0000173b7f",
            },
        },
        "cold_water_dot": {
            "platform": "switch",
            "name": "点动零冷水",
            "commands": {"off": "1404", "on": "140401"},
        },
        "cold_water_pressure": {
            "platform": "switch",
            "name": "瀑布畅洗",
            "commands": {"off": "140a", "on": "140a01"},
        },
        "water_heater": {
            "platform": "climate",
            "name": "温控",
            "commands": {str(t): f"1408{t:02x}" for t in range(32, 66)},
        },
        "mode": {
            "platform": "select",
            "name": "热水模式",
            "commands": {
                "标准洗": "140202",
                "婴儿浴": "14020020",
                "ECO": "14020002",
            },
        },
        "cold_water_conservation": {
            "platform": "select",
            "name": "零冷水模式",
            "commands": {
                "节能零冷水": "141601",
                "保温零冷水": "141600",
            },
            "include_for": {
                "保温零冷水": ["cold_hold_duration", 3, 5, 250],
            },
        },
        "cold_hold_duration": {
            "platform": "number",
            "name": "零冷水保温时长",
            "min": 0.5,
            "max": 25.0,
            "step": 0.1,
            "unit": "min",
            "scale": 10,
            "commands": {str(v): f"141600{v:02x}" for v in range(5, 251)},
        },
        "new_filter_reset": {
            "platform": "button",
            "name": "全维恒净芯复位",
            "commands": {"press": "142901"},
        },
    },
    "b6": {
        "power": {
            "platform": "switch",
            "name": "电源",
            "commands": {"off": "110101ff01", "on": "110101ff0202"},
        },
        "gear": {
            "platform": "select",
            "name": "风机档位设置",
            "commands": {
                "关": "110101ff0100",
                "低速": "110101ff0201",
                "高速": "110101ff0202",
                "爆炒": "110101ff0203",
            },
        },
        "air_curtain_switch": {
            "platform": "switch",
            "name": "风幕开关",
            "commands": {"off": "1101021700", "on": "1101021701"},
        },
        "smoke_detector": {
            "platform": "switch",
            "name": "烟感模式",
            "commands": {"off": "1101020400ff", "on": "1101020401ff"},
        },
        "smoke_detector_value": {
            "platform": "select",
            "name": "烟感灵敏度",
            "commands": {
                "关闭": "1101020400ff",
                **{f"{v}档": f"1101020401{v:02x}" for v in range(1, 8)},
            },
        },
        "temp_sense_switch": {
            "platform": "switch",
            "name": "温感开关机",
            "commands": {"off": "1101021800", "on": "1101021801"},
        },
        "intelligent_anti_dry_burning": {
            "platform": "switch",
            "name": "智能防干烧",
            "commands": {
                "off": "11010213ffffffffff00ffffffffffff",
                "on": "11010213ffffffffff01ffffffffffff",
            },
        },
        "intelligent_anti_dry_burning_sensitivity": {
            "platform": "select",
            "name": "防干烧灵敏度",
            "commands": {
                "低": "11010213ffffffffffffffffffffff00",
                "中": "11010213ffffffffffffffffffffff17",
                "高": "11010213ffffffffffffffffffffff2c",
            },
        },
        "boost_volume": {
            "platform": "number",
            "name": "爆炒风量",
            "min": 19,
            "max": 30,
            "step": 1,
            "unit": "m³/min",
            "commands": {
                str(v): f"11010213ffffffffffffff{v:02x}ffffffff"
                for v in range(19, 31)
            },
        },
        "power_off_delay_timevalue": {
            "platform": "number",
            "name": "延时关机时长",
            "min": 0,
            "max": 10,
            "step": 1,
            "unit": "min",
            "commands": {
                "0": "1101020100ffff",
                **{str(v): f"1101020101{v:02x}ff" for v in range(1, 11)},
            },
        },
        "steaming": {
            "platform": "switch",
            "name": "蒸汽洗",
            "commands": {"off": "110101ff0403", "on": "110101ff0401"},
        },
        "linkage": {
            "platform": "switch",
            "name": "烟灶联动",
            "commands": {"off": "1101020800", "on": "1101020801"},
        },
        "lightness": {
            "platform": "number",
            "name": "照明亮度",
            "commands": {
                str(v): f"11010202ff{v:02x}ffff" for v in range(10, 105, 5)
            },
        },
    },
    "e1": {
        "waterswitch": {
            "platform": "switch",
            "name": "热水洗涤设置",
            "commands": {
                "off": "81000000ffffffff00ffffffffff",
                "on": "81000000ffffffff01ffffffffff",
            },
        },
        "uvswitch": {
            "platform": "switch",
            "name": "UV 设置",
            "commands": {
                "off": "81000000ffffff00ffffffffffff",
                "on": "81000000ffffff01ffffffffffff",
            },
        },
        "knock_sensor_door_action": {
            "platform": "switch",
            "name": "敲击开门",
            "commands": {
                "off": "9007ffffffffffffffffffffff80ffff",
                "on": "9007ffffffffffffffffffffffa0ffff",
            },
        },
        "airswitch": {
            "platform": "select",
            "name": "鲜存",
            "commands": {
                "cancel": "8100000000ffffffffffffffffff",
                "waiting": "8100000001ffffffffffffffffff",
                "running": "8100000002ffffffffffffffffff",
            },
        },
        "dryswitch": {
            "platform": "select",
            "name": "烘干",
            "commands": {
                "cancel": "81000000ffffffffff00ffffffff",
                "waiting": "81000000ffffffffff01ffffffff",
                "running": "81000000ffffffffff02ffffffff",
            },
        },
        "dry_step_switch": {
            "platform": "select",
            "name": "分步烘干",
            "commands": {
                "cancel": "81000000ffff00ffffffffffffff",
                "waiting": "81000000ffff01ffffffffffffff",
            },
        },
        "air_set_hour": {
            "platform": "number",
            "name": "鲜存设定时长",
            "min": 0,
            "max": 72,
            "step": 1,
            "unit": "h",
            "commands": {
                "0": "86",
                "1": "8601",
                "2": "8602",
                "3": "8603",
                "4": "8604",
                "5": "8605",
                "6": "8606",
                "7": "8607",
                "8": "8608",
                "9": "8609",
                "10": "860a",
                "11": "860b",
                "12": "860c",
                "13": "860d",
                "14": "860e",
                "15": "860f",
                "16": "8610",
                "17": "8611",
                "18": "8612",
                "19": "8613",
                "20": "8614",
                "21": "8615",
                "22": "8616",
                "23": "8617",
                "24": "8618",
                "25": "8619",
                "26": "861a",
                "27": "861b",
                "28": "861c",
                "29": "861d",
                "30": "861e",
                "31": "861f",
                "32": "8620",
                "33": "8621",
                "34": "8622",
                "35": "8623",
                "36": "8624",
                "37": "8625",
                "38": "8626",
                "39": "8627",
                "40": "8628",
                "41": "8629",
                "42": "862a",
                "43": "862b",
                "44": "862c",
                "45": "862d",
                "46": "862e",
                "47": "862f",
                "48": "8630",
                "49": "8631",
                "50": "8632",
                "51": "8633",
                "52": "8634",
                "53": "8635",
                "54": "8636",
                "55": "8637",
                "56": "8638",
                "57": "8639",
                "58": "863a",
                "59": "863b",
                "60": "863c",
                "61": "863d",
                "62": "863e",
                "63": "863f",
                "64": "8640",
                "65": "8641",
                "66": "8642",
                "67": "8643",
                "68": "8644",
                "69": "8645",
                "70": "8646",
                "71": "8647",
                "72": "8648",
            },
        },
        "work_status": {
            "platform": "select",
            "name": "工作状态",
            "commands": {
                "power_off": "08",
                "cancel": "0801",
                "pause": "8302",
                "power_on": "0801",
                "resume": "8301",
            },
        },
        "wash_mode": {
            "platform": "select",
            "name": "洗涤程序",
            "commands": {
                "auto_wash": "080301",
                "strong_wash": "080302",
                "standard_wash": "080303",
                "eco_wash": "080304",
                "glass_wash": "080305",
                "90min_wash": "080309",
                "fast_wash": "080307",
                "soak_wash": "080308",
                "hour_wash": "080306",
                "quietnight_wash": "080313",
                "germ": "08030d",
                "self_clean": "08030a",
                "fruit_wash": "08030b",
                "待机（停止）": "08",
            },
        },
    },
}
