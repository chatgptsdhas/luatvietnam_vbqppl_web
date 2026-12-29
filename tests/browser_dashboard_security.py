"""Browser-only GD01.6a security regression; no live service requests.

Run with: python tests/browser_dashboard_security.py
Requires Playwright Chromium. Uses the real static HTML, with all networking
intercepted. The harmless sentinel checks both markup and actual event handling.
"""
from pathlib import Path
import json
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
HTML = (ROOT / "Dashboard/index.html").read_text(encoding="utf-8")
ORIGIN = "https://dashboard.fixture.test"
CONFIG = json.loads((ROOT / "vercel.json").read_text(encoding="utf-8"))
CSP = next(header["value"] for route in CONFIG["headers"] for header in route["headers"]
           if header["key"] == "Content-Security-Policy")

with sync_playwright() as playwright:
    browser = playwright.chromium.launch(headless=True)
    page = browser.new_page()
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))

    def route_request(route):
        url = route.request.url
        if url == ORIGIN + "/":
            route.fulfill(status=200, content_type="text/html; charset=utf-8", body=HTML,
                          headers={"Content-Security-Policy": CSP})
        elif url == ORIGIN + "/api/webapp":
            action = (route.request.post_data_json or {}).get("action")
            body = {"ok": True, "status": "SIGNED_OUT"} if action == "admin_session_status" else {"ok": True, "data": []}
            route.fulfill(status=200, content_type="application/json", body=json.dumps(body))
        else:
            route.abort()

    page.route("**/*", route_request)
    page.goto(ORIGIN + "/", wait_until="load")
    page.wait_for_function("typeof safeLimitedMarkup === 'function' && typeof viewDetail === 'function'")
    page.evaluate("""async () => { await refreshAdminUiStatus(); }""")
    result = page.evaluate("""() => {
        window.__gd01Executed = 0;
        const markup = '<img src=x onerror="window.__gd01Executed++"><svg onload="window.__gd01Executed++"></svg>';
        const quote = "VB' & \\" 01 " + markup;
        const row = {_rowNumber:2, 'Số hiệu':quote, 'Tên văn bản':markup, 'Loại văn bản':markup,
            'Trạng thái duyệt':'Chờ kiểm tra', 'Link Văn bản':'javascript:window.__gd01Executed++',
            'Ngày hiệu lực':markup, 'Mức độ tác động':markup, 'Bộ phận chủ trì':quote,
            'Căn cứ pháp lý':markup+'\\nDòng 2', 'Lĩnh vực':quote, 'Planner Task ID':'fixture',
            'Planner Task URL':'javascript:window.__gd01Executed++'};
        currentTab='pending'; currentRecords=[row];
        renderTable([row, {...row, _rowNumber: 'bad'}]);
        const table = document.getElementById('tableBody');
        const button = table.querySelector('.btn-reject');
        const safeTable = table.children.length === 1 && table.textContent.includes(quote) &&
            !table.querySelector('img,svg,a[href^="javascript:"]') &&
            button && button.dataset.soHieu === quote;
        button.click();
        const confirmMessage = document.getElementById('confirmMessage');
        const safeConfirm = !confirmMessage.querySelector('img,svg') && confirmMessage.textContent.includes(quote);
        openConfirmDialog({messageHtml:'<b>OK</b>'+markup, offerPlannerDelete:true, onConfirm:()=>{}});
        const checkbox = document.getElementById('restoreDeletePlannerTask');
        const safeCheckbox = checkbox && checkbox.type === 'checkbox' && !checkbox.checked;
        viewDetail(2);
        const detail = document.getElementById('detailBody');
        const safeDetail = !detail.querySelector('img,svg,a[href^="javascript:"]') && detail.textContent.includes(markup);
        currentTab='all'; populateFilters();
        const options = [...document.getElementById('filterLinhVuc').options];
        const safeOption = options.some(o => o.value === quote && o.textContent === quote);
        currentTab='incoming'; currentRecords=[{_rowNumber:2, 'Số hiệu văn bản':quote, 'Tên văn bản':markup,
            'Đính kèm văn bản (định dạng pdf)':'javascript:window.__gd01Executed++;https://fixture.test/doc.pdf'}];
        renderTable(currentRecords); viewIncomingDetail(2);
        const safeIncoming = !table.querySelector('img,svg,a[href^="javascript:"]') &&
            !detail.querySelector('a[href^="javascript:"]') && detail.querySelector('a[href="https://fixture.test/doc.pdf"]');
        showToast(markup, '<b>OK</b>'+markup);
        const toast = document.querySelector('#toast-container .toast:last-child');
        const safeToast = toast.querySelector('.toast-title').textContent === markup &&
            toast.querySelector('.toast-message b').textContent === 'OK' && !toast.querySelector('img,svg');
        const sample = '<p class="ql-align-center"><strong>Tiếng Việt</strong></p>'+
            '<a href="java&#x73;cript:window.__gd01Executed++">bad</a><a href="https://fixture.test/doc">good</a>'+
            '<img src="data:image/svg+xml;base64,AAAA"><iframe srcdoc="bad"></iframe>'+
            '<span style="color:red;position:fixed;background-image:url(https://fixture.test/leak)">color</span>'+
            '<table><tr><td colspan="2">table</td></tr></table>'+markup;
        renderIntroView({title:quote,content:sample});
        const intro=document.getElementById('introViewContent');
        const safeIntro = !intro.querySelector('iframe,svg,[onerror],[onload],a[href^="javascript:"],img[src^="data:image/svg"]') &&
            intro.querySelector('p[style]').style.textAlign === 'center' &&
            intro.querySelector('a[href="https://fixture.test/doc"]') &&
            intro.querySelector('td[colspan="2"]') &&
            !intro.innerHTML.includes('position: fixed') && !intro.innerHTML.includes('background-image');
        const urlPolicy = !safeHttpUrl('java\\nscript:alert(0)') && !safeHttpUrl('https://user@fixture.test/') &&
            !safeHttpUrl('//fixture.test/') && safeHttpUrl('https://fixture.test/doc') === 'https://fixture.test/doc';
        return {safeTable:!!safeTable,safeConfirm:!!safeConfirm,safeCheckbox:!!safeCheckbox,
                safeDetail:!!safeDetail,safeOption:!!safeOption,safeIncoming:!!safeIncoming,
                safeToast:!!safeToast,safeIntro:!!safeIntro,urlPolicy:!!urlPolicy};
    }""")
    # Attempt harmless unapproved script and event attribute under the actual
    # enforce-mode CSP. Trusted delegated click handlers above must still work.
    page.evaluate("""() => {
        window.__cspViolations = [];
        document.addEventListener('securitypolicyviolation', e => window.__cspViolations.push(e.effectiveDirective));
        const s = document.createElement('script');
        s.textContent = 'window.__gd01Executed++';
        document.head.appendChild(s);
        const b = document.createElement('button');
        b.setAttribute('onclick', 'window.__gd01Executed++');
        document.body.appendChild(b);
        b.click();
    }""")
    page.wait_for_function("window.__cspViolations.some(x => x.startsWith('script-src'))")
    page.wait_for_timeout(200)
    assert all(result.values()), result
    assert page.evaluate("window.__gd01Executed") == 0
    assert not errors, errors
    browser.close()
    print("GD01 browser XSS fixtures:", len(result), "checks PASS; enforced CSP blocked unapproved script/handler")
