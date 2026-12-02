from datetime import date


MATERIAL_LABELS = {"plastic": "페트", "can": "캔", "glass": "유리", "general": "일반"}
ERROR_LABELS = {
    "path_blocked": "길이 막힘",
    "pick_failed_repeatedly": "줍기 반복 실패",
    "low_battery": "배터리 부족",
    "return_failed": "복귀 실패",
    "device_failure": "장치 고장",
}

# class ReportText(BaseModel):
#     summary: str             # 하루 요약 2~3문장
#     check_points: list[str]  # 관리자가 확인할 것 (0~3개)

def template_summary(stats: dict) -> str:
    """그날 숫자로 한두 문장 요약을 만들어요. LLM이 없거나 실패해도 이 문장을 써요."""
    attempted = stats["pickups"] + stats["failed"]
    if stats["patrols"] == 0 and attempted == 0:
        return "오늘은 순찰 기록이 없어요."

    parts = []
    if attempted == 0:
        parts.append(f"오늘은 {stats['patrols']}번 순찰했고, 쓰레기는 발견하지 못했어요.")
    else:
        parts.append(
            f"오늘은 {stats['patrols']}번 순찰하며 쓰레기 {stats['pickups']}개를 주웠어요"
            f"(성공률 {stats['pick_success_rate']}%)."
        )
    if stats["station_visits"] > 0:
        parts.append(f"분리수거장에 {stats['station_visits']}번 다녀왔어요.")
    if stats["by_point"] and stats["by_point"][0]["count"] > 0:
        top = stats["by_point"][0]
        parts.append(f"{top['name']}에서 쓰레기가 가장 많았어요({top['count']}개).")
    if stats["outside_points"] > 0:
        parts.append(f"순찰 지점에서 먼 곳에서도 {stats['outside_points']}개를 발견했어요.")

    return " ".join(parts)


def _more(items: list, unit: str) -> str:
    """두 개 이상이면 ' 외 N개'를 붙여요."""
    return f" 외 {len(items) - 1}{unit}" if len(items) > 1 else ""


def build_unresolved(stats: dict) -> list[dict]:
    """관리자가 확인해야 할 것(못 주운 쓰레기·로봇 오류·건너뛴 지점)을 앱 카드 모양으로 만들어요.

    카드 하나에 첫 번째 기록을 보여 주고, 나머지는 '외 N개'로 줄여요. 없는 종류는 넣지 않아요.
    """
    cards = []

    failed = stats["failed_pickups"]
    if failed:
        first = failed[0]
        material = MATERIAL_LABELS.get(first["material"], first["material"])
        cards.append(
            {
                "kind": "unpickable",
                "title": f"줍지 못한 쓰레기 {len(failed)}개",
                "body": f"{first['time']} {material} · {first['reason']}{_more(failed, '개')}",
            }
        )

    errors = stats["errors"]
    if errors:
        first = errors[0]
        label = ERROR_LABELS.get(first["code"], first["code"])
        detail = f" · {first['detail']}" if first["detail"] else ""
        cards.append(
            {
                "kind": "robotError",
                "title": f"로봇 오류 {len(errors)}번",
                "body": f"{first['time']} {label}{detail}{_more(errors, '번')}",
            }
        )

    skipped = stats["skipped_points"]
    if skipped:
        first = skipped[0]
        cards.append(
            {
                "kind": "missedPoint",
                "title": f"돌지 못한 순찰 지점 {len(skipped)}곳",
                "body": f"{first['time']} {first['name']} · {first['reason']}{_more(skipped, '곳')}",
            }
        )

    return cards


def build_daily_report(stats: dict, day: date, summary:str | None = None) -> dict:
    """collect_day 결과를 앱 DailyReport 모양(snake_case)으로 바꿔요. camelCase는 스키마에서 바꿔요."""
    return {
        "date": day.isoformat(),
        "summary": summary or template_summary(stats),
        "pickups": stats["pickups"],
        "pick_success_rate": stats["pick_success_rate"],
        "patrols": stats["patrols"],
        "station_visits": stats["station_visits"],
        "by_material": [{"material": m, "count": n} for m, n in stats["by_material"].items()],
        "hourly": stats["hourly"],
        "unresolved": build_unresolved(stats),
    }

def llm_report_text(stats: dict) -> ReportText | None:
    # ask_json 호출 → None이면 None
    # 숫자 검사 실패 → None
    # 통과 → ReportText
    pass