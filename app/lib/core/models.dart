/// Plain data from the server (docs/API.md). Every reader tolerates missing or odd fields: the server may be newer.
library;

typedef Json = Map<String, dynamic>;

Json asMap(Object? v) => v is Map ? v.cast<String, dynamic>() : <String, dynamic>{};
List<Json> asMaps(Object? v) => v is List
    ? [
        for (final x in v)
          if (x is Map) x.cast<String, dynamic>(),
      ]
    : [];
List<String> asStrings(Object? v) => v is List
    ? [
        for (final x in v)
          if (x != null) '$x',
      ]
    : [];
String asText(Object? v) => v == null ? '' : '$v';
int? asInt(Object? v) => v is num ? v.toInt() : null;

DateTime? asTime(Object? v) => v is num && v > 0 ? DateTime.fromMillisecondsSinceEpoch((v * 1000).round()) : null;

class Agent {
  Agent({
    required this.id,
    required this.label,
    this.chatId,
    this.chatSource,
    this.chatTitle,
    this.chat = const {},
    this.picture = '',
    this.server,
    this.up = true,
  });
  factory Agent.from(Json j) {
    final chat = asMap(j['chat']);
    final id = asText(j['id']);
    return Agent(
      id: id,
      label: asText(j['label']).isEmpty ? id : asText(j['label']),
      chatId: chat['id'] as String?,
      chatSource: chat['source'] as String?,
      chatTitle: chat['title'] as String?,
      chat: chat,
      picture: asText(j['picture']),
      server: j['server'] is Map ? asText(asMap(j['server'])['name']) : null,
      up: j['up'] != false,
    );
  }

  /// The Hermes profile name; every route calls it `profile`.
  final String id;
  final String label;

  /// The agent's main conversation, if it has one.
  final String? chatId;
  final String? chatSource;
  final String? chatTitle;
  final Json chat;

  /// Changes with the agent's own picture; empty when it has none.
  final String picture;

  /// The name of the added server it is on (server/servers.py), and whether that one can be reached.
  final String? server;
  final bool up;
}

class Bootstrap {
  Bootstrap({
    required this.name,
    required this.version,
    required this.agents,
    required this.platforms,
    required this.voiceReady,
    required this.voiceEngine,
    required this.bridgeConnected,
    this.bridgeError,
    this.raw = const {},
  });
  factory Bootstrap.from(Json j) => Bootstrap(
    name: asText(j['name']).isEmpty ? 'Hermes' : asText(j['name']),
    version: asText(j['version']),
    agents: asMaps(j['agents']).map(Agent.from).where((a) => a.id.isNotEmpty).toList(),
    platforms: asMap(j['platforms']).map((k, v) => MapEntry(k, '$v')),
    voiceReady: asMap(j['voice'])['ready'] == true,
    voiceEngine: asText(asMap(j['voice'])['engine']),
    bridgeConnected: asMap(j['bridge'])['connected'] == true,
    bridgeError: asMap(j['bridge'])['error'] as String?,
    raw: j,
  );

  final String name;
  final String version;
  final List<Agent> agents;
  final Map<String, String> platforms;
  final bool voiceReady;
  final String voiceEngine;
  final bool bridgeConnected;
  final String? bridgeError;
  final Json raw;

  /// Every Hermes profile, also those that are not shown as agents.
  late final List<Agent> profiles = switch (asMaps(raw['profiles'])) {
    [] => agents,
    final p => p.map(Agent.from).toList(),
  };
  bool feature(String name) => asMap(raw['features'])[name] == true;
  bool get allowWrites => raw['allow_writes'] != false;
  String get timezone => asText(raw['timezone']).isEmpty ? 'UTC' : asText(raw['timezone']);
  String get home => asText(raw['home']);
}

class Session {
  Session.from(this.raw)
    : id = asText(raw['id']),
      profile = asText(raw['profile']),
      source = asText(raw['source']),
      title = asText(raw['title']),
      preview = asText(raw['preview']),
      lastAt = asTime(raw['last_at']),
      messageCount = asInt(raw['message_count']) ?? 0,
      ended = raw['ended_at'] != null,
      pinned = raw['chat_pinned'] == true,
      running = raw['turn_running'] == true,
      machine = raw['machine'] == true,
      lastMessage = asText(asMap(raw['last_message'])['text']),
      lastMessageAt = (asMap(raw['last_message'])['ts'] as num?)?.toDouble() ?? 0,
      readAt = (raw['read_at'] as num?)?.toDouble(),
      lastMessageMine = asMap(raw['last_message'])['role'] == 'user';

  final Json raw;
  final String id, profile, source, title, preview, lastMessage;
  final DateTime? lastAt;
  final int messageCount;
  final bool ended, pinned, running, machine, lastMessageMine;

  /// Main conversations only: when the newest message was written, and up to when the owner has read (null: older server).
  final double lastMessageAt;
  final double? readAt;

  String get displayTitle => title.isNotEmpty
      ? title
      : preview.isNotEmpty
      ? preview
      : 'Untitled conversation';
}

class MediaItem {
  MediaItem.from(Json j)
    : index = asInt(j['i']) ?? 0,
      kind = asText(j['kind']),
      name = asText(j['name']),
      fetchable = j['fetchable'] == true;
  final int index;
  final String kind, name;
  final bool fetchable;
}

class VoiceClip {
  VoiceClip.from(Json j)
    : id = asText(j['id']),
      transcript = asText(j['transcript']),
      seconds = (j['duration'] as num?)?.toDouble();
  final String id, transcript;
  final double? seconds;
}

class ToolCall {
  ToolCall(this.id, this.name, this.args);
  final String id, name, args;
}

/// One stored line of a conversation.
class ChatRow {
  ChatRow.from(this.raw)
    : id = asInt(raw['id']) ?? 0,
      kind = asText(raw['kind']),
      text = asText(raw['text']),
      title = asText(raw['title']),
      name = asText(raw['name']),
      toolCallId = asText(raw['tool_call_id']),
      at = asTime(raw['ts']),
      media = asMaps(raw['media']).map(MediaItem.from).toList(),
      voice = raw['voice'] is Map ? VoiceClip.from(asMap(raw['voice'])) : null,
      toolCalls = [
        for (final c in asMaps(raw['tool_calls'])) ToolCall(asText(c['id']), asText(c['name']), asText(c['args'])),
      ],
      submissionId = (raw['submission_id'] ?? asMap(raw['meta'])['submission_id']) as String?;

  final Json raw;
  final int id;
  final String kind, text, title, name, toolCallId;
  String get reasoning => asText(raw['reasoning']);
  bool get steer => raw['steer'] == true;
  bool get truncated => raw['truncated'] == true;
  bool get viaApp => asMap(raw['meta'])['via_app'] == true;
  final DateTime? at;

  /// The time exactly as the server has it.
  double get ts => (raw['ts'] as num?)?.toDouble() ?? 0;
  final List<MediaItem> media;
  final List<ToolCall> toolCalls;
  VoiceClip? voice;
  final String? submissionId;
}

/// An approval or a question the agent is waiting on. Only a tap answers it.
class Prompt {
  Prompt.from(Json j)
    : kind = asText(j['kind']),
      id = asText(j['prompt_id']),
      command = asText(j['command']),
      description = asText(j['description']),
      choices = asStrings(j['choices']);
  final String kind, id, command, description;
  final List<String> choices;
  bool get isApproval => kind == 'approval';
}

class Queued {
  Queued.from(Json j)
    : inputId = asText(j['input_id']),
      mine = j['mine'] == true,
      admissionId = asText(j['admission_id']),
      text = asText(j['text']),
      status = asText(j['status']),
      mediaCount = asInt(j['media_count']) ?? 0;
  final String admissionId, inputId, text, status;
  final int mediaCount;
  final bool mine;
}

/// Something private an agent asks for (docs/API.md, section 8).
class OwnerRequest {
  OwnerRequest.from(Json j)
    : expires = (j['expires'] as num?)?.toDouble() ?? 0,
      approval = j['approval'] == true,
      watchFor = asText(j['watch_for']),
      id = asText(j['id']),
      profile = asText(j['profile']),
      agentLabel = asText(j['label_profile']),
      kind = asText(j['kind']),
      label = asText(j['label']),
      purpose = asText(j['purpose']),
      command = asText(j['command']);
  final String id, profile, agentLabel, kind, label, purpose, command, watchFor;

  /// A yes or no about one exact action, which is in [purpose].
  final bool approval;

  /// Seconds since 1970, on the server's clock.
  final double expires;
}
