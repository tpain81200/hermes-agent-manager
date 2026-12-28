import 'dart:async';
import 'dart:typed_data';

import 'package:file_selector/file_selector.dart';
import 'package:flutter/services.dart';
import 'package:flutter_markdown_plus/flutter_markdown_plus.dart';
import 'package:material_ui/material_ui.dart';
import 'package:url_launcher/url_launcher.dart';

import '../core/app_state.dart';
import '../core/chat_controller.dart';
import '../core/models.dart';
import '../live/audio_io.dart';
import '../live/live_core.dart';
import 'cards.dart';
import 'common.dart';

Future<void> openChat(BuildContext context, String profile, String sessionId) => Navigator.of(context)
    .push(MaterialPageRoute<void>(builder: (_) => ChatPage(profile: profile, sessionId: sessionId)));

/// The agent's main conversation, or a new one when it has none.
Future<void> openAgentChat(BuildContext context, Agent agent) => attempt(context, () async {
      final id = agent.chatId ?? await AppScope.read(context).notifier!.newChat(agent.id);
      if (context.mounted) unawaited(openChat(context, agent.id, id));
    });

class ChatPage extends StatefulWidget {
  const ChatPage({super.key, required this.profile, required this.sessionId, this.embedded = false});
  final String profile, sessionId;

  /// Shown beside the list instead of on a page of its own.
  final bool embedded;

  @override
  State<ChatPage> createState() => _ChatPageState();
}

class _ChatPageState extends State<ChatPage> {
  late final AppScope _scope = AppScope.read(context);
  late final AppState _app = _scope.notifier!;
  late final ChatController _chat = _app.acquire(widget.profile, widget.sessionId);
  late VoiceClip? _heard = _chat.spokenReply.value;

  @override
  void initState() {
    super.initState();
    unawaited(_chat.ensureLoaded());
    _chat.spokenReply.addListener(_autoplay);
  }

  /// Plays the spoken answer to a voice note once, when this conversation is in front.
  void _autoplay() {
    final v = _chat.spokenReply.value;
    if (v == null || identical(v, _heard)) return;
    _heard = v;
    if (!_app.prefs.autoplay || !(ModalRoute.of(context)?.isCurrent ?? false)) return;
    unawaited(attempt(context, () => playVoice(_scope, v.id)));
  }

  @override
  void dispose() {
    _chat.spokenReply.removeListener(_autoplay);
    _scope.sound.stopFile();
    _app.release(_chat);
    super.dispose();
  }

  void _call() => startLiveCall(context, widget.profile, sessionId: widget.sessionId);

  @override
  Widget build(BuildContext context) {
    final app = AppScope.of(context);
    return ListenableBuilder(
      listenable: _chat,
      builder: (context, _) {
        final requests = app.ownerRequests.where((r) => r.profile == widget.profile);
        return Scaffold(
          appBar: AppBar(
            automaticallyImplyLeading: !widget.embedded,
            title: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
              Text(app.labelOf(widget.profile)),
              if (_chat.running || _chat.title.isNotEmpty)
                Text(_chat.running ? 'Working…' : _chat.title,
                    maxLines: 1, overflow: TextOverflow.ellipsis, style: Theme.of(context).textTheme.bodySmall),
            ]),
            actions: [
              if (_chat.canSend)
                Padding(
                  padding: const EdgeInsets.only(right: 12),
                  child: FilledButton.icon(
                      onPressed: _call, icon: const Icon(Icons.graphic_eq), label: const Text('Live')),
                ),
            ],
          ),
          body: Column(children: [
            if (!widget.embedded) const ConnectionBanner(),
            Expanded(child: _Thread(chat: _chat)),
            if (_chat.prompts.isNotEmpty || requests.isNotEmpty)
              ConstrainedBox(
                constraints: BoxConstraints(maxWidth: 844, maxHeight: MediaQuery.sizeOf(context).height * 0.45),
                child: SingleChildScrollView(
                  padding: const EdgeInsets.symmetric(horizontal: 12),
                  child: Column(children: [
                    for (final r in requests) OwnerCard(key: ValueKey(r.id), request: r),
                    for (final p in _chat.prompts) PromptCard(key: ValueKey(p.id), chat: _chat, prompt: p),
                  ]),
                ),
              ),
            _Composer(chat: _chat),
          ]),
        );
      },
    );
  }
}

Future<void> playVoice(AppScope scope, String id) async {
  final bytes = await scope.notifier!.api.bytes('/api/voice/file/$id');
  await scope.sound.playFile(bytes);
}

// ---------------------------------------------------------------------------------------------- messages

class _Thread extends StatelessWidget {
  const _Thread({required this.chat});
  final ChatController chat;

  @override
  Widget build(BuildContext context) {
    if (!chat.loaded) {
      return chat.loadError == null
          ? const Center(child: CircularProgressIndicator())
          : Hint(Icons.cloud_off, 'Could not load the conversation', chat.loadError!,
              action: FilledButton.tonal(onPressed: chat.ensureLoaded, child: const Text('Try again')));
    }
    final results = {
      for (final r in chat.rows)
        if (r.kind == 'tool_result') r.toolCallId: r.text,
    };
    final items = <Widget>[
      if (chat.hasMore)
        Center(
          child: TextButton(
              onPressed: chat.loadingMore ? null : chat.loadOlder,
              child: Text(chat.loadingMore ? 'Loading…' : 'Show older messages')),
        ),
      for (final r in chat.rows)
        if (_rowView(r, results) case final Widget w) KeyedSubtree(key: ValueKey(r.id), child: w),
      for (final o in chat.outgoing) _Mine(o),
      if (chat.reply case final ReplyStream s) _Reply(s),
    ];
    if (items.isEmpty) {
      return const Hint(Icons.waving_hand_outlined, 'Say hello', 'Write a message, or tap Live to talk.');
    }
    // Reversed, so the newest message stays in view while it grows.
    return ListView.builder(
      reverse: true,
      padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 8),
      itemCount: items.length,
      itemBuilder: (_, i) => Center(
        child: ConstrainedBox(constraints: const BoxConstraints(maxWidth: 820),
            child: SizedBox(width: double.infinity, child: items[items.length - 1 - i])),
      ),
    );
  }

  Widget? _rowView(ChatRow r, Map<String, String> results) => switch (r.kind) {
        'user' => _Bubble(row: r, chat: chat, mine: true),
        'assistant' => Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
            if (r.text.trim().isNotEmpty || r.media.isNotEmpty) _Bubble(row: r, chat: chat, mine: false),
            for (final t in r.toolCalls) _Tool(t, results[t.id]),
          ]),
        'notice' => _Notice(r),
        _ => null,
      };
}

final _voiceMarker = RegExp(r'\n?\[Voice note sent from the web app\]\s*$');

class _Bubble extends StatelessWidget {
  const _Bubble({required this.row, required this.chat, required this.mine});
  final ChatRow row;
  final ChatController chat;
  final bool mine;

  @override
  Widget build(BuildContext context) {
    final c = Theme.of(context).colorScheme;
    var text = row.text;
    if (mine && _voiceMarker.hasMatch(text)) text = row.voice?.transcript ?? text.replaceFirst(_voiceMarker, '');
    return Align(
      alignment: mine ? Alignment.centerRight : Alignment.centerLeft,
      child: Container(
        margin: const EdgeInsets.symmetric(vertical: 4),
        padding: mine ? const EdgeInsets.symmetric(horizontal: 14, vertical: 10) : const EdgeInsets.all(4),
        constraints: BoxConstraints(maxWidth: mine ? 600 : 820),
        decoration: mine ? BoxDecoration(color: c.surfaceContainerHigh, borderRadius: BorderRadius.circular(16)) : null,
        child: Column(crossAxisAlignment: CrossAxisAlignment.start, mainAxisSize: MainAxisSize.min, children: [
          for (final m in row.media) _Media(chat: chat, rowId: row.id, item: m),
          if (row.voice != null) _VoicePlayer(row.voice!),
          if (text.trim().isNotEmpty) mine ? SelectableText(text) : MessageText(text),
          if (row.at != null)
            Padding(
              padding: const EdgeInsets.only(top: 4),
              child: Text(shortTime(row.at),
                  style: Theme.of(context).textTheme.labelSmall?.copyWith(color: c.onSurfaceVariant)),
            ),
        ]),
      ),
    );
  }
}

/// Markdown from an agent. Pictures on other servers are not fetched: opening a chat must not tell anyone.
class MessageText extends StatelessWidget {
  const MessageText(this.text, {super.key});
  final String text;

  @override
  Widget build(BuildContext context) => MarkdownBody(
        data: text,
        selectable: true,
        styleSheet: MarkdownStyleSheet.fromMaterialUiTheme(Theme.of(context)),
        imageBuilder: (uri, title, alt) => Text('[picture: ${alt ?? title ?? uri.host}]'),
        onTapLink: (_, href, _) {
          final u = href == null ? null : Uri.tryParse(href);
          if (u != null && const {'http', 'https', 'mailto'}.contains(u.scheme)) {
            unawaited(launchUrl(u, mode: LaunchMode.externalApplication));
          }
        },
      );
}

class _Mine extends StatelessWidget {
  const _Mine(this.o);
  final Outgoing o;

  @override
  Widget build(BuildContext context) {
    final c = Theme.of(context).colorScheme;
    final text = o.text.isNotEmpty ? o.text : (o.isVoice ? 'Voice note' : '');
    return Align(
      alignment: Alignment.centerRight,
      child: Container(
        margin: const EdgeInsets.symmetric(vertical: 4),
        padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 10),
        constraints: const BoxConstraints(maxWidth: 600),
        decoration: BoxDecoration(
            color: c.surfaceContainerHigh.withValues(alpha: 0.6), borderRadius: BorderRadius.circular(16)),
        child: Column(crossAxisAlignment: CrossAxisAlignment.end, children: [
          for (final f in o.files) Text(f, style: TextStyle(color: c.onSurfaceVariant)),
          if (text.isNotEmpty) Text(text),
          Text(
              switch (o.state) {
                Delivery.sending => 'Sending…',
                Delivery.queued => 'Queued',
                Delivery.steered => 'Sent into the current work',
                _ => 'Sent',
              },
              style: Theme.of(context).textTheme.labelSmall?.copyWith(color: c.onSurfaceVariant)),
        ]),
      ),
    );
  }
}

class _Reply extends StatelessWidget {
  const _Reply(this.s);
  final ReplyStream s;

  @override
  Widget build(BuildContext context) => Padding(
        padding: const EdgeInsets.all(4),
        child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
          for (final t in s.tools) _toolLine(context, t.name, running: !t.done),
          if (s.text.isNotEmpty) MessageText(s.text),
          if (!s.complete)
            const Padding(
              padding: EdgeInsets.symmetric(vertical: 8),
              child: SizedBox(width: 60, child: LinearProgressIndicator()),
            ),
        ]),
      );
}

Widget _toolLine(BuildContext context, String name, {required bool running}) => Padding(
      padding: const EdgeInsets.symmetric(vertical: 4),
      child: Row(children: [
        running
            ? const SizedBox.square(dimension: 14, child: CircularProgressIndicator(strokeWidth: 2))
            : Icon(Icons.build_circle_outlined, size: 16, color: Theme.of(context).colorScheme.onSurfaceVariant),
        const SizedBox(width: 8),
        Expanded(
          child: Text(name,
              maxLines: 1,
              overflow: TextOverflow.ellipsis,
              style: TextStyle(fontFamily: 'monospace', color: Theme.of(context).colorScheme.onSurfaceVariant)),
        ),
      ]),
    );

class _Tool extends StatefulWidget {
  const _Tool(this.call, this.result);
  final ToolCall call;
  final String? result;

  @override
  State<_Tool> createState() => _ToolState();
}

class _ToolState extends State<_Tool> {
  bool _open = false;

  static String _cut(String s) => s.length > 6000 ? '${s.substring(0, 6000)}\n…' : s;

  @override
  Widget build(BuildContext context) => Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
        InkWell(
            onTap: () => setState(() => _open = !_open), child: _toolLine(context, widget.call.name, running: false)),
        if (_open) ...[
          if (widget.call.args.isNotEmpty) CommandBox(_cut(widget.call.args)),
          CommandBox(widget.result == null ? 'No result yet' : _cut(widget.result!)),
        ],
      ]);
}

class _Notice extends StatelessWidget {
  const _Notice(this.row);
  final ChatRow row;

  @override
  Widget build(BuildContext context) => Padding(
        padding: const EdgeInsets.symmetric(vertical: 6),
        child: Text(row.title.isEmpty ? 'System note' : row.title,
            textAlign: TextAlign.center,
            maxLines: 2,
            overflow: TextOverflow.ellipsis,
            style: Theme.of(context).textTheme.bodySmall),
      );
}

class _Media extends StatefulWidget {
  const _Media({required this.chat, required this.rowId, required this.item});
  final ChatController chat;
  final int rowId;
  final MediaItem item;

  @override
  State<_Media> createState() => _MediaState();
}

class _MediaState extends State<_Media> {
  late final Future<Uint8List>? _image = widget.item.kind == 'image' && widget.item.fetchable ? _fetch() : null;

  Future<Uint8List> _fetch() => widget.chat.api.bytes('/api/media/row', {
        'profile': widget.chat.profile,
        'session': widget.chat.sessionId,
        'id': '${widget.rowId}',
        'i': '${widget.item.index}',
      });

  Widget _chip(IconData icon, String text) => Padding(
        padding: const EdgeInsets.only(bottom: 6),
        child: Row(mainAxisSize: MainAxisSize.min, children: [
          Icon(icon, size: 18),
          const SizedBox(width: 6),
          Flexible(child: Text(text, overflow: TextOverflow.ellipsis)),
        ]),
      );

  @override
  Widget build(BuildContext context) {
    final m = widget.item;
    if (m.kind == 'audio' && m.fetchable) return _PlayButton(label: m.name, load: _fetch);
    if (_image == null) return _chip(m.kind == 'image' ? Icons.image_outlined : Icons.insert_drive_file_outlined, m.name);
    return FutureBuilder(
      future: _image,
      builder: (context, snap) => snap.hasError
          ? _chip(Icons.broken_image_outlined, '${m.name} (no longer kept)')
          : !snap.hasData
              ? _chip(Icons.image_outlined, m.name)
              : Padding(
                  padding: const EdgeInsets.only(bottom: 6),
                  child: GestureDetector(
                    onTap: () => showDialog<void>(
                        context: context,
                        builder: (_) => Dialog(child: InteractiveViewer(child: Image.memory(snap.data!)))),
                    child: ClipRRect(
                      borderRadius: BorderRadius.circular(10),
                      child: ConstrainedBox(
                        constraints: const BoxConstraints(maxHeight: 260, maxWidth: 360),
                        child: Image.memory(snap.data!,
                            cacheWidth: 720,
                            errorBuilder: (_, _, _) => _chip(Icons.broken_image_outlined, m.name)),
                      ),
                    ),
                  ),
                ),
    );
  }
}

class _VoicePlayer extends StatelessWidget {
  const _VoicePlayer(this.voice);
  final VoiceClip voice;

  @override
  Widget build(BuildContext context) {
    final s = voice.seconds;
    return _PlayButton(
      label: s == null ? 'Voice' : 'Voice · ${clock(Duration(seconds: s.round()))}',
      load: () => AppScope.read(context).notifier!.api.bytes('/api/voice/file/${voice.id}'),
    );
  }
}

class _PlayButton extends StatefulWidget {
  const _PlayButton({required this.label, required this.load});
  final String label;
  final Future<Uint8List> Function() load;

  @override
  State<_PlayButton> createState() => _PlayButtonState();
}

class _PlayButtonState extends State<_PlayButton> {
  bool _on = false;

  Future<void> _toggle() async {
    final sound = AppScope.read(context).sound;
    if (_on) return sound.stopFile();
    setState(() => _on = true);
    await attempt(context, () async => sound.playFile(await widget.load()));
    if (mounted) setState(() => _on = false);
  }

  @override
  Widget build(BuildContext context) => Padding(
        padding: const EdgeInsets.only(bottom: 6),
        child: FilledButton.tonalIcon(
            onPressed: _toggle, icon: Icon(_on ? Icons.stop : Icons.play_arrow), label: Text(widget.label)),
      );
}

// ---------------------------------------------------------------------------------------------- composer

class _Composer extends StatefulWidget {
  const _Composer({required this.chat});
  final ChatController chat;

  @override
  State<_Composer> createState() => _ComposerState();
}

class _ComposerState extends State<_Composer> {
  final _text = TextEditingController();
  late final _focus = FocusNode(onKeyEvent: _key);
  late final Mic _mic = AppScope.read(context).mic;

  // Voice note being recorded
  StreamSubscription<Uint8List>? _rec;
  final _pcm = BytesBuilder(copy: false);
  bool _starting = false;
  static const _maxSeconds = 300;

  ChatController get chat => widget.chat;
  int get _seconds => _pcm.length ~/ (kMicRate * 2);

  @override
  void dispose() {
    if (_rec != null) {
      unawaited(_rec!.cancel());
      unawaited(_mic.stop());
    }
    _text.dispose();
    _focus.dispose();
    super.dispose();
  }

  /// Enter sends and Shift+Enter makes a new line, with a real keyboard.
  KeyEventResult _key(FocusNode _, KeyEvent e) {
    if (e is! KeyDownEvent || e.logicalKey != LogicalKeyboardKey.enter) return KeyEventResult.ignored;
    if (HardwareKeyboard.instance.isShiftPressed || _text.value.composing.isValid) return KeyEventResult.ignored;
    unawaited(_send());
    return KeyEventResult.handled;
  }

  Future<void> _send({bool now = false}) async {
    final text = _text.text;
    if ((text.trim().isEmpty && chat.attachments.isEmpty) || chat.attachments.any((a) => !a.ready)) return;
    _text.clear();
    if (!await attempt(context, () => chat.send(text, now: now)) && mounted && _text.text.isEmpty) _text.text = text;
  }

  Future<void> _attach() async {
    final files = await openFiles(acceptedTypeGroups: [
      const XTypeGroup(
        label: 'Pictures and documents',
        extensions: [...imageTypes, ...documentTypes],
        mimeTypes: ['image/*', 'application/*', 'text/*'],
        uniformTypeIdentifiers: ['public.image', 'public.data'],
      ),
    ]);
    for (final f in files) {
      if (!mounted) return;
      if (await f.length() > 25 * 1024 * 1024) {
        if (mounted) say(context, 'This file is too large (25 MB at most).');
        continue;
      }
      final bytes = await f.readAsBytes();
      if (mounted) unawaited(attempt(context, () => chat.attach(f.name, bytes)));
    }
  }

  Future<void> _record() async {
    if (_starting) return;
    final why = chat.blocked;
    if (why != null) return say(context, why);
    setState(() => _starting = true);
    _pcm.clear();
    AppScope.read(context).sound.stopFile();
    await attempt(context, () async {
      final stream = await _mic.start(call: false);
      if (!mounted) return _mic.stop();
      _rec = stream.listen((d) {
        final before = _seconds;
        _pcm.add(Uint8List.fromList(d));
        if (_seconds != before && mounted) setState(() {});
        if (_seconds >= _maxSeconds) unawaited(_stop(send: true));
      });
    });
    if (mounted) setState(() => _starting = false);
  }

  Future<void> _stop({required bool send}) async {
    final rec = _rec;
    if (rec == null) return;
    setState(() => _rec = null);
    await _mic.stop();
    await rec.cancel();
    final pcm = _pcm.takeBytes();
    final seconds = pcm.length / (kMicRate * 2);
    if (!send || !mounted) return;
    if (seconds < 0.5) return say(context, 'That was too short.');
    await attempt(context, () => chat.sendVoice(wavFromPcm(pcm), seconds));
  }

  Future<void> _interrupt() async {
    if (await confirm(context, 'Stop the agent?', 'It stops what it is doing in this conversation.', 'Stop') &&
        mounted) {
      await attempt(context, chat.interrupt);
    }
  }

  @override
  Widget build(BuildContext context) {
    final c = Theme.of(context).colorScheme;
    if (!chat.canSend) {
      return Padding(
        padding: const EdgeInsets.all(16),
        child: Text('This conversation has ended. It can only be read.', style: TextStyle(color: c.onSurfaceVariant)),
      );
    }
    return SafeArea(
      top: false,
      child: Center(
        heightFactor: 1,
        child: ConstrainedBox(
          constraints: const BoxConstraints(maxWidth: 844),
          child: Padding(
            padding: const EdgeInsets.fromLTRB(12, 4, 12, 12),
            child: Column(mainAxisSize: MainAxisSize.min, crossAxisAlignment: CrossAxisAlignment.stretch, children: [
              for (final q in chat.queued) _queued(q),
              if (chat.attachments.isNotEmpty)
                Wrap(spacing: 6, children: [
                  for (final a in chat.attachments)
                    InputChip(
                      avatar: a.ready
                          ? Icon(a.isImage ? Icons.image_outlined : Icons.insert_drive_file_outlined, size: 18)
                          : const CircularProgressIndicator(strokeWidth: 2),
                      label: Text(a.name),
                      onDeleted: () => chat.removeAttachment(a),
                    ),
                ]),
              if (chat.blocked case final String why)
                Padding(
                  padding: const EdgeInsets.only(bottom: 6),
                  child: Text(why, style: TextStyle(color: c.onSurfaceVariant)),
                ),
              _rec != null ? _recording(c) : _writing(c),
            ]),
          ),
        ),
      ),
    );
  }

  Widget _recording(ColorScheme c) => Row(children: [
        Icon(Icons.fiber_manual_record, color: c.error),
        const SizedBox(width: 8),
        Expanded(child: Text('Recording  ${clock(Duration(seconds: _seconds))}')),
        TextButton(onPressed: () => _stop(send: false), child: const Text('Discard')),
        const SizedBox(width: 8),
        FilledButton.icon(
            onPressed: () => _stop(send: true), icon: const Icon(Icons.send), label: const Text('Send')),
      ]);

  Widget _writing(ColorScheme c) => ValueListenableBuilder(
        valueListenable: _text,
        builder: (context, value, _) {
          final ready = chat.attachments.any((a) => a.ready);
          final waiting = chat.attachments.any((a) => !a.ready);
          final has = value.text.trim().isNotEmpty || ready;
          final can = has && !waiting && chat.blocked == null;
          return Row(crossAxisAlignment: CrossAxisAlignment.end, children: [
            IconButton(tooltip: 'Attach files', onPressed: _attach, icon: const Icon(Icons.attach_file)),
            Expanded(
              child: TextField(
                controller: _text,
                focusNode: _focus,
                minLines: 1,
                maxLines: 6,
                textCapitalization: TextCapitalization.sentences,
                decoration: InputDecoration(
                    hintText: chat.running ? 'Agent is working. Sending queues.' : 'Message', isDense: true),
              ),
            ),
            const SizedBox(width: 4),
            if (!has)
              IconButton(
                  tooltip: 'Record a voice note',
                  onPressed: _starting ? null : _record,
                  icon: const Icon(Icons.mic_none)),
            if (chat.running && has)
              IconButton(
                  tooltip: 'Send now, into the running work',
                  onPressed: can ? () => _send(now: true) : null,
                  icon: const Icon(Icons.bolt)),
            chat.running && !has
                ? IconButton.filledTonal(tooltip: 'Stop', onPressed: _interrupt, icon: const Icon(Icons.stop))
                : IconButton.filled(
                    tooltip: chat.running ? 'Queue' : 'Send',
                    onPressed: can ? _send : null,
                    icon: const Icon(Icons.arrow_upward)),
          ]);
        },
      );

  Widget _queued(Queued q) => Row(children: [
        const Icon(Icons.schedule, size: 16),
        const SizedBox(width: 8),
        Expanded(
            child: Text(q.text.isEmpty ? '(attachment)' : q.text, maxLines: 1, overflow: TextOverflow.ellipsis)),
        TextButton(onPressed: () => attempt(context, () => chat.sendQueuedNow(q)), child: const Text('Send now')),
        IconButton(
            tooltip: 'Remove from queue',
            onPressed: () => attempt(context, () => chat.cancelQueued(q)),
            icon: const Icon(Icons.close, size: 18)),
      ]);
}
