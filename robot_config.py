import re
from collections import defaultdict


def parse_globals(source):
    # 去掉注释，同时保留换行，保证定义行号准确
    clean = re.sub(
        r"//[^\n]*|/\*[\s\S]*?\*/",
        lambda match: re.sub(r"[^\n]", " ", match.group()),
        source,
    )

    result = []

    # 匹配：pros::Motor Intake(17);
    # 也支持跨多行的 LemLib 构造函数
    pattern = (
        r"\b((?:pros|lemlib)::\w+)"
        r"\s+(\w+)\s*\((.*?)\)\s*;"
    )

    for match in re.finditer(pattern, clean, re.S):
        type_name, name, arguments = match.groups()

        ports = []
        status = "已读取配置"
        tokens = None

        # 电机组的第一个参数是端口列表
        if type_name == "pros::MotorGroup":
            group = re.match(r"\s*\{([^}]*)\}", arguments)
            tokens = group.group(1).split(",") if group else []

        # 这些设备的第一个参数是单个端口
        elif type_name in {
            "pros::Motor",
            "pros::Rotation",
            "pros::Imu",
            "pros::Distance",
        }:
            tokens = [arguments.split(",")[0]]

        if tokens is not None:
            # 只把纯整数识别为已确定的端口
            if tokens and all(
                re.fullmatch(r"[+-]?\d+", token.strip())
                for token in tokens
            ):
                # 负号表示反向，实际端口号取绝对值
                ports = [
                    f"Smart {abs(int(token))}"
                    for token in tokens
                ]
            else:
                status = "端口表达式待解析"

        elif type_name == "pros::ADIDigitalOut":
            adi = re.match(
                r"""\s*['"]([A-Ha-h])['"]""",
                arguments,
            )
            if adi:
                ports = [f"ADI {adi.group(1).upper()}"]
            else:
                status = "端口表达式待解析"

        result.append({
            "name": name,
            "type": type_name,
            "config": " ".join(arguments.split()),
            "line": clean.count("\n", 0, match.start()) + 1,
            "ports": ports,
            "status": status,
        })

    # 识别普通变量，例如 bool clawPistonState = true;
    variable_pattern = (
        r"^[ \t]*((?:const\s+)?"
        r"(?:bool|int|uint32_t|float|double))"
        r"\s+(\w+)\s*=\s*([^;]+);"
    )

    for match in re.finditer(variable_pattern, clean, re.M):
        type_name, name, value = match.groups()

        result.append({
            "name": name,
            "type": type_name,
            "config": value.strip(),
            "line": clean.count("\n", 0, match.start()) + 1,
            "ports": [],
            "status": "源码初始值",
        })

    # 记录每个端口被哪些对象使用
    owners = defaultdict(list)

    for entry in result:
        for port in entry["ports"]:
            owners[port].append(entry["name"])

    # 标记重复使用的端口
    for entry in result:
        conflicts = []

        for port in set(entry["ports"]):
            if len(owners[port]) > 1:
                names = ", ".join(owners[port])
                conflicts.append(f"{port}：{names}")

        if conflicts:
            entry["status"] = "端口冲突：" + "；".join(conflicts)

    # 按源码中的定义顺序显示
    result.sort(key=lambda entry: entry["line"])

    return result