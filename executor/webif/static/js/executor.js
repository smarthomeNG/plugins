/* Web interface of the executor plugin. Texts are set in window.executorTexts by index.html. */
document.addEventListener('DOMContentLoaded', () => {
	'use strict';

	const EXAMPLES = 'examples/';
	const MAX_HINTS = 200;
	const POLL_INTERVAL = 300;  // ms between two requests for new output
	const POLL_RETRIES = 5;     // failed requests in a row until the page gives up
	const FILE_TIMEOUT = 15000; // ms until the page stops waiting for a script being loaded, saved or deleted
	const text = window.executorTexts;
	const $id = (id) => document.getElementById(id);

	let scripts = { scripts: [], examples: [] };
	let current = '';          // name of the loaded script, empty for new code
	let hints = [];
	let running = false;
	let runId = '';            // started code that can be cancelled
	let cancelling = false;
	let fileBusy = false;      // a script is being loaded, saved or deleted
	let errorLine = null;      // line handle marked in the editor
	let messageTimer = null;

	// ---------------------------------------------------------------- settings of this browser

	function readSetting(name, fallback) {
		try { return localStorage.getItem('executor_' + name) || fallback; } catch (e) { return fallback; }
	}

	function writeSetting(name, value) {
		try { localStorage.setItem('executor_' + name, value); } catch (e) { /* storage is blocked */ }
	}

	// ---------------------------------------------------------------- requests

	async function request(path, params, post, signal) {
		const body = new URLSearchParams(params || {});
		const response = await fetch(post ? path : path + '?' + body, {
			method: post ? 'POST' : 'GET',
			headers: { 'X-Requested-With': 'XMLHttpRequest' },
			body: post ? body : undefined,
			signal: signal,
		});
		if (!response.ok) throw new Error(response.status + ' ' + response.statusText);
		return response.json();
	}

	function showMessage(message, failed) {
		clearTimeout(messageTimer);
		$id('message').textContent = message;
		$id('message').classList.toggle('ex-failed', Boolean(failed));
		if (!failed) messageTimer = setTimeout(() => { $id('message').textContent = ''; }, 4000);
	}

	function showFailure(error) {
		showMessage(text.no_connection + ' (' + error.message + ')', true);
	}

	// ---------------------------------------------------------------- editor

	const editor = CodeMirror($id('editor'), {
		mode: 'python',
		lineNumbers: true,
		indentUnit: 4,
		matchBrackets: true,
		autoCloseBrackets: true,
		foldGutter: true,
		gutters: ['CodeMirror-linenumbers', 'CodeMirror-foldgutter'],
		extraKeys: {
			'Ctrl-Enter': run,
			'Cmd-Enter': run,
			'Ctrl-Space': (cm) => showHints(cm, true),
			'Ctrl-Q': (cm) => cm.foldCode(cm.getCursor()),
			'Ctrl-/': 'toggleComment',
			'Cmd-/': 'toggleComment',
			'Tab': (cm) => cm.somethingSelected()
				? cm.indentSelection('add')
				: cm.replaceSelection(' '.repeat(cm.getOption('indentUnit'))),
			'Shift-Tab': 'indentLess',
		},
	});

	function isDirty() {
		return !editor.isClean();
	}

	function mayDiscard() {
		return !isDirty() || confirm(text.unsaved);
	}

	function clearErrorLine() {
		if (errorLine) editor.removeLineClass(errorLine, 'background', 'ex-error-line');
		errorLine = null;
	}

	function setCode(code, name) {
		clearErrorLine();
		$id('btn-goto').hidden = true;
		editor.setValue(code);
		editor.clearHistory();
		editor.markClean();
		current = name;
		$id('filename').value = name.startsWith(EXAMPLES) ? name.slice(EXAMPLES.length) : name;
		updateState();
	}

	function updateState() {
		$id('dirty').hidden = !isDirty();
		$id('btn-delete').disabled = !current || current.startsWith(EXAMPLES);
		document.querySelectorAll('.ex-lists button').forEach((button) => {
			button.setAttribute('aria-current', String(button.dataset.name === current));
		});
	}

	editor.on('change', () => {
		$id('dirty').hidden = !isDirty();
	});

	// ---------------------------------------------------------------- autocomplete

	function findHints(cm, anywhere) {
		const cursor = cm.getCursor();
		const line = cm.getLine(cursor.line);
		let start = cursor.ch;
		let end = cursor.ch;
		while (start && /[\w.$]/.test(line.charAt(start - 1))) start--;
		while (end < line.length && /[\w.$]/.test(line.charAt(end))) end++;
		const word = line.slice(start, end).toLowerCase();
		if (!anywhere && word.length < 3) return null;
		const list = hints.filter((hint) => anywhere
			? hint.text.toLowerCase().includes(word)
			: hint.text.toLowerCase().startsWith(word)).slice(0, MAX_HINTS);
		return { list: list, from: CodeMirror.Pos(cursor.line, start), to: CodeMirror.Pos(cursor.line, end) };
	}

	function showHints(cm, anywhere) {
		cm.showHint({ hint: () => findHints(cm, anywhere), completeSingle: false });
	}

	editor.on('inputRead', (cm, change) => {
		if (!cm.state.completionActive && change.origin === '+input' && /[\w.]$/.test(change.text[0])) showHints(cm, false);
	});

	request('get_autocomplete').then((data) => {
		hints = data.items.map((name) => ({ text: name, displayText: name + ' | Item' }))
			.concat(data.plugins.map((name) => ({ text: name, displayText: name + ' | Plugin' })))
			.sort((a, b) => a.text.localeCompare(b.text));
	}).catch((error) => console.warn('autocomplete not available:', error));

	// ---------------------------------------------------------------- list of scripts

	const ORDERS = {
		'time-desc': (a, b) => b.mtime - a.mtime,
		'time-asc': (a, b) => a.mtime - b.mtime,
		'alpha-asc': (a, b) => a.name.localeCompare(b.name),
		'alpha-desc': (a, b) => b.name.localeCompare(a.name),
	};

	function renderList(list, entries, prefix) {
		const search = $id('script-search').value.trim().toLowerCase();
		const shown = entries
			.filter((entry) => entry.name.slice(prefix.length).toLowerCase().includes(search))
			.sort(ORDERS[$id('script-order').value]);
		list.replaceChildren(...shown.map((entry) => {
			const row = document.createElement('li');
			const button = document.createElement('button');
			row.className = 'ex-entry';
			button.type = 'button';
			button.dataset.name = entry.name;
			button.textContent = entry.name.slice(prefix.length);
			button.title = new Date(entry.mtime * 1000).toLocaleString();
			button.addEventListener('click', () => load(entry.name));
			row.append(button);
			return row;
		}));
		if (!shown.length) {
			const row = document.createElement('li');
			row.textContent = text.no_scripts;
			list.append(row);
		}
	}

	function renderLists() {
		renderList($id('list-scripts'), scripts.scripts, '');
		renderList($id('list-examples'), scripts.examples, EXAMPLES);
		updateState();
	}

	async function refreshLists() {
		scripts = await request('get_filelist');
		renderLists();
	}

	// ---------------------------------------------------------------- files

	/*
	 * Sends a request for a script and passes the answer to apply(). Until then the editor is locked and no other
	 * script can be requested, so that the answer always belongs to what the editor shows.
	 */
	async function requestFile(path, params, post, apply) {
		const abort = new AbortController();
		const timer = setTimeout(() => abort.abort(), FILE_TIMEOUT);
		lockEditor(true);
		try {
			const result = await request(path, params, post, abort.signal);
			if (!result.ok) return showMessage(result.message, true);
			apply(result);
		} catch (error) {
			showFailure(error);
		} finally {
			clearTimeout(timer);
			lockEditor(false);
		}
	}

	function lockEditor(locked) {
		fileBusy = locked;
		editor.setOption('readOnly', locked);
		$id('filename').readOnly = locked;
	}

	async function load(name) {
		if (fileBusy || !mayDiscard()) return;
		await requestFile('get_code', { filename: name }, false, (result) => {
			setCode(result.code, name);
			showMessage('');
			editor.focus();
		});
	}

	async function save() {
		if (fileBusy) return;
		let name = $id('filename').value.trim();
		if (!name) {
			$id('filename').focus();
			return showMessage(text.no_filename, true);
		}
		if (!name.endsWith('.py')) name += '.py';
		if (name !== current && scripts.scripts.some((entry) => entry.name === name)
			&& !confirm(name + '\n' + text.overwrite)) return;
		await requestFile('save_code', { filename: name, code: editor.getValue() }, true, (result) => {
			current = result.filename;
			$id('filename').value = current;
			editor.markClean();
			updateState();
			showMessage(text.saved);
			refreshLists().catch(showFailure);
		});
	}

	async function remove() {
		if (fileBusy || !current || !confirm(current + '\n' + text.delete)) return;
		await requestFile('delete_file', { filename: current }, true, () => {
			setCode('', '');
			showMessage(text.deleted);
			refreshLists().catch(showFailure);
		});
	}

	// ---------------------------------------------------------------- execution

	function setRunState(state, failed) {
		$id('run-state').textContent = state;
		$id('run-state').classList.toggle('ex-failed', Boolean(failed));
	}

	function gotoLine(line) {
		editor.setCursor({ line: line - 1, ch: 0 });
		editor.scrollIntoView(null, 80);
		editor.focus();
	}

	/* Follows the output like a terminal, unless the user has scrolled up. */
	function keepAtEnd(change) {
		const box = document.querySelector('.ex-result-body');
		const atEnd = box.scrollHeight - box.scrollTop - box.clientHeight < 30;
		change();
		if (atEnd) box.scrollTop = box.scrollHeight;
	}

	function showOutput(output) {
		if (!output) return;
		keepAtEnd(() => $id('output').append(output));
		$id('btn-copy').disabled = false;
	}

	const wait = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

	/* Shows the output of a started code until it has ended, returns the last answer. */
	async function followRun(id) {
		let offset = 0;
		let failures = 0;
		for (let delay = 50; ; delay = POLL_INTERVAL) {
			await wait(delay);
			let answer;
			try {
				answer = await request('get_output', { run_id: id, offset: offset });
				failures = 0;
			} catch (error) {
				if (++failures >= POLL_RETRIES) throw error;
				continue;
			}
			if (!answer.ok) throw new Error(answer.message);
			offset = answer.offset;
			showOutput(answer.output);
			if (answer.finished) return answer;
		}
	}

	function showResult(result) {
		keepAtEnd(() => {
			$id('error').textContent = result.error;
			$id('error').hidden = !result.error;
		});
		const empty = !$id('output').textContent && !result.error;
		if (empty) $id('output').textContent = text.no_output;
		$id('btn-copy').disabled = empty;
		$id('btn-goto').hidden = !result.line;
		if (result.line) {
			$id('btn-goto').textContent = text.line + ' ' + result.line;
			$id('btn-goto').onclick = () => gotoLine(result.line);
			errorLine = editor.addLineClass(result.line - 1, 'background', 'ex-error-line');
		}
	}

	async function run() {
		if (running) return;
		running = true;
		$id('btn-run').disabled = true;
		$id('btn-copy').disabled = true;
		$id('btn-goto').hidden = true;
		$id('error').hidden = true;
		$id('output').textContent = '';
		clearErrorLine();
		const start = Date.now();
		cancelling = false;
		const showTime = () => setRunState((cancelling ? text.cancelling : text.running) + ' … ' + Math.round((Date.now() - start) / 1000) + ' s');
		showTime();
		const timer = setInterval(showTime, 1000);
		try {
			const started = await request('exec_code', { eline: editor.getValue() }, true);
			runId = started.id;
			$id('btn-cancel').hidden = false;
			const result = await followRun(runId);
			showResult(result);
			const state = result.cancelled ? text.cancelled : (result.error ? text.failed : text.done);
			setRunState(state + ' · ' + result.duration + ' s', result.error);
		} catch (error) {
			setRunState(text.no_connection + ' (' + error.message + ')', true);
		} finally {
			clearInterval(timer);
			running = false;
			$id('btn-cancel').hidden = true;
			$id('btn-run').disabled = false;
		}
	}

	async function cancel() {
		try {
			await request('cancel_code', { run_id: runId }, true);
			cancelling = true;
			if (running) setRunState(text.cancelling + ' …');
		} catch (error) { showFailure(error); }
	}

	async function copyResult() {
		const parts = [$id('output').textContent, $id('error').hidden ? '' : $id('error').textContent];
		const content = parts.filter(Boolean).join('\n');
		if (navigator.clipboard) {
			await navigator.clipboard.writeText(content);
		} else {  // without https the browser offers no clipboard object
			const area = document.createElement('textarea');
			area.value = content;
			document.body.append(area);
			area.select();
			document.execCommand('copy');
			area.remove();
		}
		showMessage(text.copied);
	}

	// ---------------------------------------------------------------- height of the result

	const main = document.querySelector('.ex-main');
	const splitter = $id('splitter');

	function setResultHeight(percent) {
		const height = Math.min(80, Math.max(12, percent));
		main.style.setProperty('--ex-result-height', height + '%');
		splitter.setAttribute('aria-valuenow', String(Math.round(height)));
		writeSetting('result_height', height);
		editor.refresh();
	}

	splitter.addEventListener('pointerdown', (event) => {
		splitter.setPointerCapture(event.pointerId);
		event.preventDefault();
	});
	splitter.addEventListener('pointermove', (event) => {
		if (!splitter.hasPointerCapture(event.pointerId)) return;
		const box = main.getBoundingClientRect();
		setResultHeight((box.bottom - event.clientY) / box.height * 100);
	});
	splitter.addEventListener('keydown', (event) => {
		const step = { ArrowUp: 5, ArrowDown: -5 }[event.key];
		if (!step) return;
		event.preventDefault();
		setResultHeight(parseFloat(readSetting('result_height', '38')) + step);
	});

	// ---------------------------------------------------------------- start

	$id('btn-run').addEventListener('click', run);
	$id('btn-cancel').addEventListener('click', cancel);
	$id('btn-new').addEventListener('click', () => {
		if (fileBusy || !mayDiscard()) return;
		setCode('', '');
		editor.focus();
	});
	$id('btn-save').addEventListener('click', save);
	$id('btn-delete').addEventListener('click', remove);
	$id('btn-copy').addEventListener('click', () => copyResult().catch((error) => showMessage(error.message, true)));
	$id('script-search').addEventListener('input', renderLists);
	$id('script-order').addEventListener('change', (event) => {
		writeSetting('order', event.target.value);
		renderLists();
	});
	document.addEventListener('keydown', (event) => {
		if ((event.ctrlKey || event.metaKey) && !event.altKey && event.key.toLowerCase() === 's') {
			event.preventDefault();
			save().catch(showFailure);
		}
	});
	window.addEventListener('beforeunload', (event) => {
		if (isDirty()) event.preventDefault();
	});

	const order = readSetting('order', 'time-desc');
	$id('script-order').value = order in ORDERS ? order : 'time-desc';
	setResultHeight(parseFloat(readSetting('result_height', '38')) || 38);
	refreshLists().catch(showFailure);
	editor.focus();
});
