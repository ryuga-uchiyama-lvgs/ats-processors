import pandas as pd
import csv
import time
import re
from bs4 import BeautifulSoup
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import Select
from selenium.common.exceptions import InvalidSessionIdException, TimeoutException

HRMOS_DETAIL_COLUMNS = (
    "求人カテゴリ", "雇用形態", "募集人数", "概要・業務内容", "必須スキル・経験",
    "歓迎スキル・経験", "求める人物像", "勤務時間", "休日・休暇", "想定給与",
)


def extract_hrmos_details(html):
    """HRMOS の求人詳細ページから、掲載されている項目だけを取り出す。"""
    soup = BeautifulSoup(html, "html.parser")
    fields = {}
    richtext = None
    for row in soup.select("tr"):
        label = row.find("th", recursive=False)
        value = row.find("td", recursive=False)
        if not label or not value:
            continue
        key = label.get_text(" ", strip=True).strip("【】 ")
        fields[key] = value.get_text(" ", strip=True)
        if key == "仕事についての詳細":
            richtext = value.select_one(".richtext-form")

    details = dict.fromkeys(HRMOS_DETAIL_COLUMNS, "")
    for column, labels in {
        "求人カテゴリ": ("求人カテゴリ", "職種カテゴリ"),
        "雇用形態": ("雇用形態",),
        "募集人数": ("募集人数", "採用人数", "採用予定"),
        "勤務時間": ("勤務時間", "就業時間"),
        "休日・休暇": ("休日・休暇", "休日", "休暇"),
        "想定給与": ("給与", "想定給与"),
    }.items():
        details[column] = next((fields[label] for label in labels if fields.get(label)), "")

    if richtext is None:
        return details

    sections = []
    for child in richtext.find_all(recursive=False):
        if child.name in ("h1", "h2", "h3", "h4"):
            sections.append((child.get_text(" ", strip=True), []))
        elif child.get_text(" ", strip=True):
            if not sections:
                sections.append(("", []))
            sections[-1][1].append(child.get_text("\n", strip=True))

    overview_headings = (
        "事業", "サービス概要", "募集背景", "業務内容", "仕事内容", "案件名",
        "担当工程", "ポジションの魅力", "業務環境", "チーム体制", "メンバー構成",
    )
    overview = [
        f"{heading}\n{body}".strip()
        for heading, parts in sections
        if not heading or any(term in heading for term in overview_headings)
        if (body := "\n".join(parts))
    ]
    details["概要・業務内容"] = "\n\n".join(overview)
    if not details["概要・業務内容"]:
        details["概要・業務内容"] = fields.get("仕事についての詳細", "")

    skill_sections = ("必須", "歓迎", "求める能力", "求めるスキル", "採用条件")
    required, preferred = [], []
    marker = re.compile(r"[【\[]\s*(必須|歓迎)[^】\]]*[】\]]")
    for heading, parts in sections:
        # 「仕事内容」の中に必須・歓迎要件が続く求人もある。
        if not any(term in heading for term in skill_sections) and not marker.search("\n".join(parts)):
            continue
        bucket = "必須" if "必須" in heading and "歓迎" not in heading else (
            "歓迎" if "歓迎" in heading and "必須" not in heading else (
                "必須" if heading == "採用条件" else None
            )
        )
        for line in "\n".join(parts).splitlines():
            match = marker.search(line)
            if match:
                bucket = match.group(1)
                line = (line[:match.start()] + line[match.end():]).strip()
            if bucket == "必須" and "歓迎" in line and not match:
                preferred.append(line.strip())
            elif line.strip() and bucket:
                (required if bucket == "必須" else preferred).append(line.strip())
    details["必須スキル・経験"] = "\n".join(required)
    details["歓迎スキル・経験"] = "\n".join(preferred)

    for heading, parts in sections:
        if "求める人物像" in heading:
            details["求める人物像"] = "\n".join(parts)
        if not details["勤務時間"] and heading in ("稼働条件", "就業条件", "勤務条件"):
            details["勤務時間"] = "\n".join(parts)
    return details


def crawl_site(driver, date_str, media_name, filename, allowed_companies=None):
    results = []
    company_links = driver.find_elements(By.CSS_SELECTOR, "a[href^='/agent/corporates/']")

    for company_link in company_links:
        try:
            company_name = company_link.find_element(By.CSS_SELECTOR, "span.normal").text.strip()
            if allowed_companies and company_name not in allowed_companies:
                continue
            href = company_link.get_attribute("href")
            driver.execute_script("window.open(arguments[0]);", href)
            driver.switch_to.window(driver.window_handles[1])
            time.sleep(2)

            job_elements = driver.find_elements(By.CSS_SELECTOR, "a[href*='/jobs/'] span.normal")
            if not job_elements:
                try:
                    WebDriverWait(driver, 10).until(
                        EC.presence_of_element_located((By.CSS_SELECTOR, "a[href*='/jobs/'] span.normal"))
                    )
                    job_elements = driver.find_elements(By.CSS_SELECTOR, "a[href*='/jobs/'] span.normal")
                except TimeoutException:
                    print(f"🔎 [hrmos] 求人0件: {company_name}")
            jobs = []
            for job in job_elements:
                job_title = job.text.strip()
                parent = job.find_element(By.XPATH, "./ancestor::a[1]")
                job_url = parent.get_attribute("href")
                job_company = company_name
                if allowed_companies:
                    labels = parent.find_elements(By.CSS_SELECTOR, "span.midpriority")
                    if labels:
                        listed_company = labels[0].text.strip()
                        if listed_company.startswith("合同会社"):
                            job_company = listed_company
                jobs.append((job_title, job_url, job_company))

            for job_title, job_url, job_company in jobs:
                details = dict.fromkeys(HRMOS_DETAIL_COLUMNS, "")
                try:
                    driver.get(job_url.rstrip("/") + "/detail")
                    WebDriverWait(driver, 15).until(
                        EC.presence_of_element_located((By.XPATH, "//th[normalize-space()='仕事についての詳細']"))
                    )
                    details = extract_hrmos_details(driver.page_source)
                except Exception as e:
                    if isinstance(e, InvalidSessionIdException):
                        raise
                    print(f"⚠️ [hrmos] 求人詳細の取得失敗: {job_url} | {type(e).__name__}")

                results.append({
                    "取得日": date_str,
                    "媒体名": media_name,
                    "会社名": job_company,
                    "求人ページ用": job_url,
                    "募集職種": job_title,
                    **details,
                })

            driver.close()
            driver.switch_to.window(driver.window_handles[0])

        except Exception as e:
            print(f"❌ {company_name} | エラー: {e}")
            if isinstance(e, InvalidSessionIdException):
                raise
            continue

    pd.DataFrame(results).to_csv(filename, index=False)
    print(f"✅ [hrmos] 出力完了: {filename}")


def crawl_talentio(driver, date_str, media_name, filename):
    results = []

    while True:
        try:
            WebDriverWait(driver, 10).until(
                EC.presence_of_element_located((By.CSS_SELECTOR, "table tr.table__row--hoverable"))
            )
            print("📄 正しい求人行の描画を検知")
        except:
            print("❌ 求人行が見つかりません")
            break

        rows = driver.find_elements(By.CSS_SELECTOR, "table tr.table__row--hoverable")
        print(f"🔍 正常行数: {len(rows)}")

        for row in rows:
            try:
                cols = row.find_elements(By.TAG_NAME, "td")
                job_title = cols[2].text.strip() if len(cols) > 2 else ""
                company = cols[3].text.strip() if len(cols) > 3 else ""

                results.append({
                    "取得日": date_str,
                    "媒体名": media_name,
                    "会社名": company,
                    "求人名": job_title
                })
            except Exception as e:
                print(f"❌ 行取得失敗: {e}")
                continue

        # 次ページが押せるか確認
        # (2025年10月にTalentio側の構造変更あり: a[aria-label] → アイコン入りbutton)
        try:
            next_btn = driver.find_element(
                By.XPATH,
                '//ul[contains(@class,"pagination__paginator")]'
                '//i[contains(@class,"fa-angle-right")]/ancestor::button[1]'
            )
            parent_li = next_btn.find_element(By.XPATH, './ancestor::li[1]')
            if "pagination__item--disabled" in parent_li.get_attribute("class") or next_btn.get_attribute("disabled"):
                print("⏹ 最終ページに到達しました")
                break
            else:
                print("➡️ 次ページへ遷移")
                driver.execute_script("arguments[0].click();", next_btn)
                time.sleep(2)
        except Exception as e:
            print(f"⛔ ページネーションのクリック失敗: {e}")
            break


    pd.DataFrame(results).to_csv(filename, index=False)
    print(f"✅ [talentio] 出力完了: {filename}")

def get_job_list(driver):
    from selenium.webdriver.common.by import By
    import time
    from selenium.webdriver.support.ui import WebDriverWait
    from selenium.webdriver.support import expected_conditions as EC

    job_elements = driver.find_elements(By.CSS_SELECTOR, ".p-jobOffer__NameInTable")
    job_list = []
    for job_el in job_elements:
        job_title = job_el.text.strip()
        job_el.click()
        time.sleep(1)
        WebDriverWait(driver, 10).until(
            EC.presence_of_element_located((By.CLASS_NAME, "p-personalInfo__table"))
        )
        job_url = driver.current_url
        job_list.append((job_title, job_url))
        driver.back()
        WebDriverWait(driver, 10).until(
            EC.presence_of_element_located((By.CLASS_NAME, "p-jobOffer__NameInTable"))
        )
    return job_list

import csv
import time
from selenium.webdriver.support.ui import Select, WebDriverWait
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.common.by import By

FIELDS_MAP = {
    # 会社名はあとで企業切替時の値をセット
    "求人ページ用": None,  # URLは詳細遷移時に取得
    "募集職種": "管理用求人名",
    "求人カテゴリ": "求人カテゴリ",
    "雇用形態": "雇用形態",
    "募集人数": "定員(募集人数)",
    "概要・業務内容": "募集要項",
    "必須スキル・経験": "必須スキル・経験",
    "歓迎スキル・経験": "歓迎スキル・経験",
    "求める人物像": "求める人物像",
    "勤務時間": "勤務時間",
    "休日・休暇": "休日・休暇",
    "想定給与": "想定給与",
}

CSV_COLUMNS = [
    "取得日", "媒体名", "会社名", "求人ページ用", "募集職種", "求人カテゴリ", "雇用形態",
    "募集人数", "概要・業務内容", "必須スキル・経験", "歓迎スキル・経験", "求める人物像",
    "勤務時間", "休日・休暇", "想定給与"
]

def extract_jobcan_details(driver, fields):
    from selenium.webdriver.common.by import By
    details = {}
    for col_name, th_label in fields.items():
        if th_label is None:
            continue
        value = ""
        try:
            value = driver.find_element(
                By.XPATH, f'//th[text()="{th_label}"]/following-sibling::td/pre'
            ).text.strip()
        except Exception:
            try:
                value = driver.find_element(
                    By.XPATH, f'//th[text()="{th_label}"]/following-sibling::td'
                ).text.strip()
            except Exception:
                value = ""
        details[col_name] = value
    return details

def crawl_jobcan(driver, today, media_name, filename):
    with open(filename, mode='w', newline='', encoding='utf-8') as f:
        writer = csv.writer(f)
        writer.writerow(CSV_COLUMNS)

        select_elem = Select(driver.find_element(By.ID, "change_agent_client"))
        companies = [
            (option.get_attribute("value"), option.text.strip())
            for option in select_elem.options
            if option.get_attribute("value")
        ]

        for idx, (value, company_name) in enumerate(companies):
            try:
                print(f"\n🏢 [{idx+1}/{len(companies)}] 企業切替: {company_name}")
                select_elem = Select(driver.find_element(By.ID, "change_agent_client"))
                select_elem.select_by_value(value)
                time.sleep(2)

                driver.get("https://ats.jobcan.jp/job_offers")
                print(f"  🌐 現在URL: {driver.current_url}")
                time.sleep(3)

                try:
                    WebDriverWait(driver, 15).until(
                        EC.presence_of_element_located((By.CSS_SELECTOR, "p.p-jobOffer__NameInTable"))
                    )
                except Exception as e:
                    print(f"  ⏰ [WARN] 求人リスト要素が15秒以内に見つかりません: {e}")

                job_elements = driver.find_elements(By.CSS_SELECTOR, "p.p-jobOffer__NameInTable")
                print(f"  🔎 求人数: {len(job_elements)}")

                if not job_elements:
                    print(f"  🛑 求人が見つかりません（企業: {company_name}）")
                    continue

                # ページネーション含めて全求人取得
                while True:
                    job_elements = driver.find_elements(By.CSS_SELECTOR, "p.p-jobOffer__NameInTable")
                    for index in range(len(job_elements)):
                        try:
                            job_elements = driver.find_elements(By.CSS_SELECTOR, "p.p-jobOffer__NameInTable")
                            job = job_elements[index]
                            driver.execute_script("arguments[0].click();", job)
                            time.sleep(2)

                            details = extract_jobcan_details(driver, FIELDS_MAP)
                            row = [
                                today,                # 取得日
                                media_name,           # 媒体名
                                company_name,         # 会社名（企業切替名をそのまま入れる！）
                                driver.current_url,   # 求人ページ用
                                details.get("募集職種", ""),
                                details.get("求人カテゴリ", ""),
                                details.get("雇用形態", ""),
                                details.get("募集人数", ""),
                                details.get("概要・業務内容", ""),
                                details.get("必須スキル・経験", ""),
                                details.get("歓迎スキル・経験", ""),
                                details.get("求める人物像", ""),
                                details.get("勤務時間", ""),
                                details.get("休日・休暇", ""),
                                details.get("想定給与", ""),
                            ]
                            writer.writerow(row)
                            print(f"    ✅ {details.get('募集職種', '(No Name)')} 取得")

                            driver.back()
                            time.sleep(2)
                        except Exception as e:
                            print(f"    ⚠️ 求人詳細取得エラー: {e}")
                            try:
                                driver.back()
                                time.sleep(2)
                            except Exception:
                                pass
                            continue

                    try:
                        next_button = driver.find_element(By.CSS_SELECTOR, 'a[aria-label="Next"]')
                        aria_hidden = next_button.get_attribute("aria-hidden")
                        if aria_hidden == "true":
                            print("  ⏹ 最終ページに到達")
                            break
                        else:
                            driver.execute_script("arguments[0].click();", next_button)
                            time.sleep(3)
                    except Exception:
                        print("  ⛔ ページネーション終了またはエラー")
                        break

            except Exception as e:
                print(f"❌ {company_name} 切替時エラー: {e}")
                time.sleep(2)
                continue
