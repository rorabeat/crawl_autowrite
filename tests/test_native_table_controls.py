"""Local browser regression; does not connect to Naver or the user profile."""
from pathlib import Path
import subprocess
import sys
from source.core.subprocess_runner import external_popen


def test_native_table_controls_in_browser():
    script = r'''import sys
sys.stdout.reconfigure(encoding="utf-8")
sys.stderr.reconfigure(encoding="utf-8")
if sys.platform == 'win32':
    import ctypes
    ctypes.windll.kernel32.SetDllDirectoryW(None)

from pathlib import Path
from types import SimpleNamespace
from playwright.sync_api import sync_playwright
import editor
from md_parser import ParsedMarkdown

document = """<!doctype html><style>
  .se-cell-controlbar { display:flex; } td { box-sizing:border-box; height:35px; border:1px solid; padding:8px; overflow-wrap:anywhere; }
  .se-table { position:relative; } table { width:900px; table-layout:fixed; border-collapse:collapse; }
  .se-sidebar { position:fixed;right:0;top:0;bottom:0;width:320px;background:white;z-index:9999; }
  .se-section-text { min-height:40px; } .se-text-paragraph { min-height:20px; }
</style>
<button data-group="documentToolbar" data-name="table">표</button>
<button data-name="cell-background-color">셀 배경색</button><button class="se-color-palette" title="#e2e2e2">회색</button>
<aside class="se-sidebar se-sidebar-interaction"><button class="se-sidebar-close-button" onclick="this.parentElement.style.display='none'">팝업 닫기</button><button class="se-sidebar-element-delete-button" onclick="throw Error('must never delete sidebar content')">삭제</button></aside>
<div class="se-section-text" contenteditable="true"></div>
<script>
var activeSection = document.querySelector('.se-section-text');
var selectedTable, selectedRow=0;
document.querySelector('[data-name=cell-background-color]').onclick=()=>{};
document.querySelector('.se-color-palette').onclick=()=>{
  [...selectedTable.querySelectorAll('tr')][selectedRow].querySelectorAll('td').forEach(c=>c.style.backgroundColor='#e2e2e2');
};
document.addEventListener('focusin', event => {
  const section = event.target.closest('.se-section-text');
  if (section) activeSection = section;
});
document.querySelector('[data-name=table]').onclick = () => {
  document.querySelectorAll('.overlay').forEach(e=>e.remove());
  let component = document.createElement('div');
  component.className = 'se-component se-table';
  component.dataset.rows = 2; component.dataset.cols = 4;
  activeSection.after(component);
  const nextSection = document.createElement('div');
  nextSection.className = 'se-section-text'; nextSection.contentEditable = 'true';
  const bottom=document.createElement('button'); bottom.className='se-canvas-bottom-button'; bottom.textContent='body';
  bottom.onclick=()=>{component.after(nextSection);bottom.remove();};
  component.after(bottom);
  let selected = '';
  function render() {
    const rows = Number(component.dataset.rows), cols = Number(component.dataset.cols);
    document.querySelectorAll('.overlay').forEach(e=>e.remove());
    component.innerHTML = '<div class="se-cell-controlbar-row"></div><div class="se-cell-controlbar-column"></div><table class="se-table-content"><tbody></tbody></table><button class="se-context-menu-button-delete">삭제</button>';
    for (const axis of ['row','column']) {
      const bar = component.querySelector('.se-cell-controlbar-' + axis);
      const count = axis === 'row' ? rows : cols;
      for (let n = 0; n < count; n++) {
        const select = document.createElement('button'); select.className='se-cell-select-button'; select.textContent='선택';
        select.onclick = () => { selected=axis; selectedTable=component; selectedRow=n; }; bar.appendChild(select);
        const add = document.createElement('button'); add.className='se-cell-add-button'; add.textContent='+';
        add.onclick = () => { const key = axis === 'row' ? 'rows' : 'cols'; component.dataset[key] = Number(component.dataset[key])+1; render(); }; bar.appendChild(add);
      }
    }
    component.querySelector('.se-context-menu-button-delete').onclick = () => {
      const key = selected === 'row' ? 'rows' : 'cols'; component.dataset[key] = Number(component.dataset[key])-1; render();
    };
    const menu=document.createElement('div'); menu.className='overlay';menu.style.cssText='position:fixed;right:0;top:80px;width:300px';
    const equal=document.createElement('button'); equal.className='se-context-menu-button-equal-width'; equal.textContent='equal';
    equal.onclick=()=>{component.dataset.equalized='yes';}; menu.appendChild(equal);
    menu.appendChild(component.querySelector('.se-context-menu-button-delete'));
    for(const axis of ['row','column']) menu.appendChild(component.querySelector('.se-cell-controlbar-'+axis));
    document.body.appendChild(menu);
    const body=component.querySelector('tbody');
    for (let r=0; r<rows; r++) {
      const tr=document.createElement('tr'); tr.className='se-tr';
      for (let c=0; c<cols; c++) {
        const td=document.createElement('td'); td.className='se-cell';
        td.style.width=(100/cols)+'%';
        td.onclick=()=>{selectedTable=component;};
        td.innerHTML='<div><p class="se-text-paragraph" contenteditable="false"></p></div>';
        const edit = e => { e.currentTarget.contentEditable='true'; e.currentTarget.focus(); };
        td.querySelector('p').addEventListener(r === 0 && c === 0 ? 'dblclick' : 'click', edit);
        tr.appendChild(td);
      }
      body.appendChild(tr);
    }
    const handleBar=document.createElement('div'); handleBar.className='se-cell-size-controlbar-width';
    handleBar.style.cssText='display:none;position:absolute;top:0;bottom:0;width:12px';
    const handle=document.createElement('button'); handle.className='se-cell-size-button';
    handle.style.cssText='width:12px;height:100%;padding:0';handleBar.appendChild(handle);component.appendChild(handleBar);
    let boundary=0, drag=null;
    component.querySelectorAll('td').forEach(cell=>cell.onmousemove=e=>{
      if(drag)return;
      const rect=cell.getBoundingClientRect();
      if(Math.abs(e.clientX-rect.right)<3 && cell.cellIndex<cols-1){
        boundary=cell.cellIndex;handleBar.style.left=(rect.right-component.getBoundingClientRect().left-6)+'px';
        handleBar.style.display='block';
      }
    });
    handle.onmousedown=e=>{
      const cells=[...component.querySelector('tr').cells];
      drag={x:e.clientX,widths:cells.map(c=>c.getBoundingClientRect().width),index:boundary};e.preventDefault();
    };
    document.onmousemove=e=>{
      if(!drag)return;
      const values=[...drag.widths], delta=e.clientX-drag.x;
      values[drag.index]+=delta; values[drag.index+1]-=delta;
      component.querySelectorAll('tr').forEach(r=>[...r.cells].forEach((c,i)=>c.style.width=(values[i]/900*100)+'%'));
    };
    document.onmouseup=()=>{drag=null;handleBar.style.display='none';};
  }
  render();
};
</script>"""
with sync_playwright() as p:
    browser=p.chromium.launch(headless=True)
    page=browser.new_page(viewport={'width':1280,'height':1000})
    frame=SimpleNamespace(locator=page.locator, owner=SimpleNamespace(page=page))
    for lines, shape in [
        (['| A |','| --- |'], (1,1)),
        (['| A | B | C |','| --- | --- | --- |','| 1 | '+('long description '*12)+' | 100 |','| 2 | short | 200 |'], (3,3)),
        (['| A | B |','| --- | --- |'] + ['| row | value |'] * 7, (8,2)),
        (['| A | B | C |','| --- | --- | --- |'] + ['| row | value | third |'] * 6, (7,3)),
        (['| A | B |','| --- | --- |','| one | two |'], (2,2)),
        (['| A | B | C | D |','| --- | --- | --- | --- |','| 1 | 2 | 3 | 4 |','| 5 | 6 | 7 | 8 |','| 9 | 10 | 11 | 12 |'], (4,4)),
    ]:
        page.set_content(document)
        editor.input_body(frame, ParsedMarkdown('제목', lines, []), Path('.'))
        table=page.locator('.se-component.se-table')
        assert not page.locator('.se-sidebar').is_visible()
        assert editor._table_shape(table) == shape
        assert table.locator('td').first.inner_text() == 'A'
        expected = {(1,1): 'A', (2,2): 'two', (4,4): '12', (8,2): 'value', (7,3): 'third', (3,3): '200'}[shape]
        assert table.locator('td').last.inner_text() == expected
        assert table.locator('tr').first.locator('td').evaluate_all('es=>es.every(e=>!e.style.backgroundColor)')
        if shape[1] > 1: assert table.get_attribute('data-equalized') == 'yes'
    page.set_content(document)
    lines = ['첫 문장', '', '| 이름 | 값 |', '| --- | --- |', '| 하나 | 둘 |', '',
             '표 사이 문장', '', '| 번호 | 설명 |', '| --- | --- |', '| 1 | 끝 |', '', '마지막 문장']
    editor.input_body(frame, ParsedMarkdown('제목', lines, []), Path('.'))
    blocks = page.locator('.se-section-text, .se-component.se-table')
    assert blocks.count() == 5
    assert '첫 문장' in blocks.nth(0).inner_text()
    assert '하나' in blocks.nth(1).inner_text()
    assert '표 사이 문장' in blocks.nth(2).inner_text()
    assert '번호' in blocks.nth(3).inner_text()
    assert '마지막 문장' in blocks.nth(4).inner_text()
    page.evaluate("""() => {
        const button = document.querySelector('[data-name=table]');
        const insert = button.onclick;
        button.onclick = () => {
            insert();
            const tables = document.querySelectorAll('.se-component.se-table');
            tables[0].before(tables[tables.length - 1]);
        };
    }""")
    try:
        editor._insert_native_table(frame, editor.MarkdownTable([['X']], ()))
        raise AssertionError('unexpected placement must leave existing tables intact')
    except editor.EditorError as exc:
        assert '표 생성 확인' in str(exc)
        assert page.locator('.se-table').last.locator('td').last.inner_text() == '끝'
    page.set_content('<div class="se-section-text" contenteditable="true"></div>')
    editor.TABLE_TIMEOUT_MS = 300
    try:
        editor.input_body(frame, ParsedMarkdown('제목', ['| A | B |','| --- | --- |','| 1 | 2 |'], []), Path('.'))
        raise AssertionError('missing table toolbar must fail')
    except editor.EditorError:
        pass
    page.set_content(document)
    original_fit = editor._fit_table_row_heights
    def corrupt_cell(frame, table):
        original_fit(frame, table)
        table.locator('tr:last-child p').first.evaluate("p => p.textContent = 'changed after cell input'")
    editor._fit_table_row_heights = corrupt_cell
    try:
        editor.input_body(frame, ParsedMarkdown('제목', ['| A | B |','| --- | --- |','| 1 | 2 |'], []), Path('.'))
        raise AssertionError('late cell corruption must stop the write')
    except editor.EditorError as exc:
        assert '최종 셀 검증' in str(exc)
        assert '행=2, 열=1' in str(exc.__cause__)
        assert 'changed after cell input' not in str(exc.__cause__)
    finally:
        editor._fit_table_row_heights = original_fit

    page.set_content(document)
    page.evaluate("""() => {
        document.addEventListener('dblclick', event => event.stopPropagation(), true);
    }""")
    try:
        editor.input_body(frame, ParsedMarkdown('제목', ['| PRIVATE_CELL |','| --- |'], []), Path('.'))
        raise AssertionError('typing without a caret in the target cell must fail')
    except editor.EditorError as exc:
        assert '셀 입력 (1행 1열)' in str(exc)
        assert '입력 커서' in str(exc.__cause__)
        assert 'PRIVATE_CELL' not in page.locator('body').inner_text()

    edit_context_document = """<table><tr><td class="se-cell"><div class="se-text-paragraph">\u200b</div></td></tr></table>
    <script>
    const host = document.querySelector('.se-text-paragraph');
    host.onmousedown = () => setTimeout(() => {
        const editContext = new EditContext();
        host.editContext = editContext;
        editContext.addEventListener('textupdate', () => host.textContent = editContext.text);
        host.focus();
    }, 100);
    </script>"""
    page.route('https://editor.test/', lambda route: route.fulfill(content_type='text/html', body=edit_context_document))
    page.goto('https://editor.test/')
    assert page.evaluate('typeof EditContext') == 'function'
    cell = page.locator('td')
    editor._focus_table_cell(cell, page, 1, 1)
    assert not cell.locator('.se-text-paragraph').evaluate('host => host.isContentEditable')
    page.keyboard.insert_text('한글 입력')
    assert cell.inner_text() == '한글 입력'

    # SmartEditor displays the selection in the cell and receives typing in a shared iframe.
    page.set_content("""<style>td { width: 120px; }</style><table><tr>
        <td><p class="se-text-paragraph">&#8203;</p></td>
        <td><p class="se-text-paragraph">&#8203;</p></td>
        </tr></table><iframe id="input_buffer123"
        srcdoc="<div contenteditable='true' tabindex='0'>buffer</div>"></iframe>""")
    page.evaluate("""() => {
        const [first, second] = document.querySelectorAll('.se-text-paragraph');
        const buffer = document.querySelector('iframe');
        const input = buffer.contentDocument.querySelector('[contenteditable]');
        first.onclick = second.onclick = () => setTimeout(() => {
            getSelection().collapse(first.firstChild, 0);
            buffer.contentWindow.focus();
            input.focus();
        }, 0);
        input.onbeforeinput = event => {
            event.preventDefault();
            getSelection().anchorNode.parentElement.textContent = event.data;
        };
    }""")
    cells = page.locator('td')
    editor._focus_table_cell(cells.first, page, 1, 1)
    page.keyboard.insert_text('한글 표 셀')
    assert cells.first.inner_text() == '한글 표 셀'
    try:
        editor._focus_table_cell(cells.last, page, 1, 2)
        raise AssertionError('shared input buffer must use the target cell selection')
    except editor.EditorError:
        assert cells.last.inner_text() == '\u200b'
    page.locator('iframe').evaluate("iframe => iframe.id = 'unrelated123'")
    try:
        editor._focus_table_cell(cells.first, page, 1, 1)
        raise AssertionError('an unrelated iframe must not receive table input')
    except editor.EditorError:
        assert cells.first.inner_text() == '한글 표 셀'

    # A missing color swatch must not turn a fully populated table into text.
    page.set_content(document)
    page.locator('[data-name=cell-background-color], .se-color-palette').evaluate_all('els => els.forEach(el => el.remove())')
    lines = ['이전 문단', '| 쿠폰 | 할인 | 기간 | 받는 곳 |', '| --- | ---: | --- | --- |',
             '| JAL | 5,000엔 | 1월 | 공식 행사 |', '| 이온스타일 | 5% | 1월 | 바코드 |',
             '| 이온몰 | 500엔 | 미표기 | QR 교환 |', '다음 문단']
    editor.input_body(frame, ParsedMarkdown('제목', lines, []), Path('.'))
    assert page.locator('.se-table').count() == 1
    assert page.locator('.se-table tr').count() == 4
    assert page.locator('.se-table td').count() == 16
    assert page.locator('.se-table td').last.inner_text() == 'QR 교환'
    assert '다음 문단' in page.locator('.se-section-text').last.inner_text()
    assert '│' not in page.locator('body').inner_text()

    # A native resize handle covers the centre of the column selection strip.
    page.set_content("""<button id="select" style="position:absolute;left:30px;top:30px;width:100px;height:16px" onclick="this.dataset.clicked='yes'">select</button><div style="position:absolute;left:30px;top:34px;width:100px;height:10px;background:grey"></div>""")
    editor._click_table_control(page.locator('#select'))
    assert page.locator('#select').get_attribute('data-clicked') == 'yes'
    fractions=editor._table_column_fractions([['번호','설명','가격'],['1','상세 설명 '*40,'100원']])
    assert fractions[1]>fractions[0] and fractions[1]>fractions[2]
    for count in range(1,13):
        ratios=editor._table_column_fractions([['A']*count,['설명 '*i for i in range(count)]])
        assert abs(sum(ratios)-1)<1e-8
        assert all(r>=.5/count-1e-8 for r in ratios)

    page.set_content(document)
    drag_original = editor._drag_table_boundary
    editor._drag_table_boundary = lambda *args: None
    try:
        lines = ['| 번호 | 설명 | 가격 |', '| --- | --- | --- |',
                 '| 1 | 설명이 긴 표입니다 | 100원 |', '| 2 | 다음 항목 | 200원 |']
        editor.input_body(frame, ParsedMarkdown('제목', lines, []), Path('.'))
        assert editor._table_shape(page.locator('.se-component.se-table')) == (3, 3)
        assert page.locator('td').last.inner_text() == '200원'
    finally:
        editor._drag_table_boundary = drag_original

    editor.LINK_STYLE_TIMEOUT_MS = 150
    page.set_content('<iframe id="mainFrame" width="800" height="500"></iframe>')
    inner = page.frame_locator('#mainFrame')
    doc = page.frames[1]
    doc.set_content("""<button data-group="documentToolbar" data-name="oglink">open</button>
        <div contenteditable="true" class="se-section-text">
          <p class="se-text-paragraph">PRIVATE_ANCHOR 유지</p>
          <p class="se-text-paragraph">정상 출처</p>
          <p class="se-text-paragraph">PRIVATE_ANCHOR</p>
          <p class="se-text-paragraph">다음 문단</p>
        </div>
        <div id="popup" hidden>
          <input class="se-popup-oglink-input">
          <button class="se-popup-oglink-button">search</button>
          <button class="se-popup-button-confirm" disabled>insert</button>
          <button class="se-popup-close-button">close</button>
        </div>""")
    doc.evaluate("""() => {
        const popup = document.querySelector('#popup');
        const confirm = popup.querySelector('.se-popup-button-confirm');
        window.searches = window.inserts = 0;
        document.querySelector('[data-name=oglink]').onclick = () => popup.hidden = false;
        popup.querySelector('.se-popup-oglink-button').onclick = () => {
            if (++window.searches === 4) confirm.disabled = false;
        };
        confirm.onclick = () => {
            window.inserts++;
            popup.hidden = true;
            document.querySelectorAll('p')[1].outerHTML =
                '<div class="se-component se-oglink"><a href="https://good.test/">ok</a></div>';
        };
        popup.querySelector('.se-popup-close-button').onclick = () => popup.hidden = true;
    }""")
    assert editor._apply_link(inner, 'PRIVATE_ANCHOR', 1, 'https://example.test/PRIVATE_PATH', link_number=2) is None
    assert doc.evaluate('[window.searches, window.inserts]') == [2, 0]
    assert not doc.locator('#popup').is_visible()
    assert doc.locator('p').all_text_contents() == [
        'PRIVATE_ANCHOR 유지', '정상 출처', 'PRIVATE_ANCHOR', '다음 문단',
    ]
    assert editor._apply_link(inner, '정상 출처', 0, 'https://good.test/')
    assert doc.evaluate('[window.searches, window.inserts]') == [4, 1]
    assert not doc.locator('#popup').is_visible()
    editor.verify_link_cards(inner, ['https://good.test/'])

    doc.locator('body').evaluate("""body => {
        body.innerHTML = `<div class="se-section-text" contenteditable="true">
            <p class="se-text-paragraph">같은 출처</p><p class="se-text-paragraph">바로가기</p>
            <p class="se-text-paragraph">같은 출처</p><p class="se-text-paragraph">바로가기</p>
            <p class="se-text-paragraph">다음 문단</p></div>`;
    }""")
    assert editor._remove_failed_link(inner, 1, '같은 출처', link_number=2)
    assert [text for text in doc.locator('p').all_text_contents() if text.strip()] == [
        '같은 출처', '바로가기', '다음 문단',
    ]
    assert not editor._remove_failed_link(inner, 0, '다음', link_number=1)
    assert doc.get_by_text('다음 문단', exact=True).count() == 1

    editor.DEFAULT_TIMEOUT_MS = 1000
    for target, expected in [('document', True), ('parent.document', True), ('null', False)]:
        page.set_content('<iframe id="mainFrame"></iframe>')
        inner = page.frame_locator('#mainFrame')
        inner.locator('body').evaluate("""(body, target) => {
            body.innerHTML = '<button>저장</button><p class="se-component">임시저장되었습니다</p>';
            body.querySelector('button').onclick = () => {
                body.dataset.clicked = String(Number(body.dataset.clicked || 0) + 1);
                const dest = target === 'document' ? document : target === 'parent.document' ? parent.document : null;
                if (!dest) return;
                const toast = dest.createElement('div');
                toast.textContent = '임시 저장이 완료되었습니다.';
                dest.body.append(toast);
                setTimeout(() => toast.remove(), 0);
            };
        }""", target)
        assert editor.save_draft(page) is expected
        assert inner.locator('body').get_attribute('data-clicked') == '1'

    with page.expect_popup() as popup:
        page.evaluate("window.open('about:blank')")
    closing_page = popup.value
    closing_page.set_content('<iframe id="mainFrame" srcdoc="<button onclick=&quot;setTimeout(() => top.close(), 30)&quot;>저장</button>"></iframe>')
    assert editor.save_draft(closing_page) is False
    assert closing_page.is_closed()
    browser.close()
'''
    root = Path(__file__).resolve().parents[1]
    with external_popen([sys.executable, '-c', script], cwd=root / 'source' / 'NaverAutoWrite',
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, encoding='utf-8', errors='replace') as process:
        try:
            stdout, stderr = process.communicate(timeout=60)
        except subprocess.TimeoutExpired:
            process.kill()
            process.communicate(timeout=10)
            raise
    assert process.returncode == 0, stdout + stderr
    assert "PRIVATE_" not in stdout + stderr
