"""台灣導購文案硬性風控過濾器（0-Token 純規則引擎）。

檢查項目：
  1. medical_claim       ：醫療療效禁詞（食藥署／衛福部高風險違規詞）
  2. mainland_jargon     ：大陸電商用語（去除廣告味與外來電商腔）
  3. prohibited_diversion：違規導流／誇大絕對宣稱
  4. unverified_msrp     ：防灌水原價檢查（宣稱現省／幾折卻無跨平台比價依據）
  5. missing_disclosure  ：缺少利益揭露警語（分潤／聯盟導購合規要求）
  6. missing_cross_border_disclosure：提及淘寶等跨境購物卻未提醒海外直送／運費／到貨時間需自行留意
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Optional

MEDICAL_CLAIM_PATTERNS: tuple[tuple[str, str], ...] = (
    (r"根治", "宣稱根治疾病"),
    (r"(?:具備|擁有|超強|顯著)?療效", "宣稱醫療療效"),
    (r"(?:預防|對抗|防|抗)(?:癌|腫瘤|失智|中風|三高)", "宣稱預防或治療重大疾病"),
    (r"(?:降|控制|改善)(?:血壓|血糖|血脂|膽固醇|糖尿病|高血壓)", "宣稱改善生理數據或疾病"),
    (r"(?:快速|保證|7天|七天|一週)?(?:瘦身|減肥|燃脂)(?:見效|成功|神器)", "誇大減肥瘦身宣稱"),
    (r"排毒養顏|清宿便治|殺菌治|消炎止痛", "涉醫療或生理機能宣稱"),
    (r"藥效|醫療級效果|醫師推薦治療", "涉醫療背書或藥效宣稱"),
)

MAINLAND_JARGON_PATTERNS: tuple[tuple[str, str], ...] = (
    (r"親們|各位親|寶子們|家人們誰懂", "大陸電商稱呼用語"),
    (r"包郵|滿額包郵", "大陸用語（台灣請用「免運」）"),
    (r"領券拍|拍下立減|馬上拍下|拍一發二", "大陸用語（台灣請用「領券下單／現折」）"),
    (r"秒殺寶貝|寶貝詳情|好評返現", "大陸電商用語"),
    (r"全網最低價|全網底價", "誇大且屬大陸電商套話"),
    (r"種草|拔草|閉眼入|衝就完了|薅羊毛", "非台灣自然口語（請改台灣用語）"),
    (r"性價比拉滿|YYDS|絕絕子", "非台灣自然口語"),
)

PROHIBITED_DIVERSION_PATTERNS: tuple[tuple[str, str], ...] = (
    (r"私訊領隱藏碼|加賴領紅包|加LINE領現金", "違規導流話術"),
    (r"保證(?:全網|全台)?最低|絕對最低價|買貴退十倍", "無法舉證的絕對性保證"),
    (r"無效(?:全額)?退費|保證有效", "誇大效果承諾"),
    (r"先震撼後冷靜|三盆冷水|潑冷水", "禁用套路話術"),
)

SAVINGS_CLAIM_RE = re.compile(r"(?:現省\s*\$?\d+|省下?\s*\$?\d+|原價\s*\$?\d+|\d(?:\.\d)?\s*折)")
VERIFICATION_EVIDENCE_RE = re.compile(
    r"(?:他站最低|跨網實測|跨平台實測|比價(?:依據|結果)?|市價基準|"
    r"(?:momo|PChome|Yahoo|蝦皮|酷澎|ETMall|飛比|BigGo)\s*\$?\d)"
)
DISCLOSURE_RE = re.compile(r"(?:分潤|聯盟|導購連結|回饋連結|商業合作|利益揭露)")
CROSS_BORDER_KEYWORDS_RE = re.compile(r"(?:淘寶|1688|天貓|跨境購|海外賣家)")
CROSS_BORDER_DISCLOSURE_RE = re.compile(r"(?:海外(?:賣家)?直送|境外出貨|運費(?:與|、)?到貨|到貨時間(?:較長|不一|依賣家)|自行(?:留意|確認)運費)")


def lint_text(
    text: str,
    *,
    source_name: str = "<inline>",
    require_disclosure: bool = True,
    require_price_evidence: bool = True,
) -> dict[str, Any]:
    """對單段文案執行硬性合規檢查，回傳結構化結果。"""
    content = text or ""
    violations: list[dict[str, Any]] = []

    def _scan(patterns: tuple[tuple[str, str], ...], rule: str, severity: str = "error") -> None:
        for pat, reason in patterns:
            for m in re.finditer(pat, content, flags=re.IGNORECASE):
                line_no = content.count("\n", 0, m.start()) + 1
                violations.append({
                    "rule": rule,
                    "severity": severity,
                    "match": m.group(0),
                    "line": line_no,
                    "reason": reason,
                })

    _scan(MEDICAL_CLAIM_PATTERNS, "medical_claim", "error")
    _scan(MAINLAND_JARGON_PATTERNS, "mainland_jargon", "error")
    _scan(PROHIBITED_DIVERSION_PATTERNS, "prohibited_diversion", "error")

    if require_price_evidence and SAVINGS_CLAIM_RE.search(content):
        if not VERIFICATION_EVIDENCE_RE.search(content):
            sample = SAVINGS_CLAIM_RE.search(content)
            line_no = content.count("\n", 0, sample.start()) + 1 if sample else 1
            violations.append({
                "rule": "unverified_msrp",
                "severity": "error",
                "match": sample.group(0) if sample else "",
                "line": line_no,
                "reason": "文案宣稱現省／原價／折數，但未附跨平台實測比價依據（例如「他站最低(momo) $xxx」或跨網實測價）",
            })

    if require_disclosure and content.strip():
        if not DISCLOSURE_RE.search(content):
            violations.append({
                "rule": "missing_disclosure",
                "severity": "error",
                "match": "",
                "line": max(1, content.count("\n") + 1),
                "reason": "缺少聯盟分潤／導購利益揭露警語（例如「※ 部分連結含聯盟分潤，價格以結帳頁為準」）",
            })

    cb_match = CROSS_BORDER_KEYWORDS_RE.search(content)
    if cb_match and not CROSS_BORDER_DISCLOSURE_RE.search(content):
        line_no = content.count("\n", 0, cb_match.start()) + 1
        violations.append({
            "rule": "missing_cross_border_disclosure",
            "severity": "error",
            "match": cb_match.group(0),
            "line": line_no,
            "reason": "文案提及淘寶／跨境購物但未提醒海外直送、運費與到貨時間需自行留意（我方僅賺分潤，不經手物流與客服）",
        })

    errors = [v for v in violations if v["severity"] == "error"]
    return {
        "source": source_name,
        "passed": len(errors) == 0,
        "error_count": len(errors),
        "violations": violations,
    }


def lint_path(
    target: Path,
    *,
    require_disclosure: bool = True,
    require_price_evidence: bool = True,
) -> dict[str, Any]:
    """檢查單一檔案或整個 drafts/ 資料夾中的所有 .txt / .md / .json 文案。"""
    files: list[Path] = []
    if target.is_file():
        files = [target]
    elif target.is_dir():
        for ext in ("*.md", "*.txt", "*.json"):
            files.extend(sorted(target.rglob(ext)))

    results: list[dict[str, Any]] = []
    for f in files:
        raw = f.read_text(encoding="utf-8")
        if f.suffix.lower() == ".json":
            try:
                parsed = json.loads(raw)
                text = json.dumps(parsed, ensure_ascii=False, indent=2)
            except json.JSONDecodeError:
                text = raw
        else:
            text = raw
        results.append(
            lint_text(
                text,
                source_name=str(f),
                require_disclosure=require_disclosure,
                require_price_evidence=require_price_evidence,
            )
        )

    total_errors = sum(r["error_count"] for r in results)
    return {
        "target": str(target),
        "files_checked": len(results),
        "passed": len(results) > 0 and total_errors == 0,
        "total_errors": total_errors,
        "results": results,
    }
