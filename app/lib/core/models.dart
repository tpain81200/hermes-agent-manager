/// Plain data from the server (docs/API.md). Every reader tolerates missing or odd fields: the server may be newer.
library;

typedef Json = Map<String, dynamic>;

Json asMap(Object? v) => v is Map ? v.cast<String, dynamic>() : <String, dynamic>{};
List<Json> asMaps(Object? v) => v is List ? [for (final x in v) if (x is Map) x.cast<String, dynamic>()] : [];
List<String> asStrings(Object? v) => v is List ? [for (final x in v) if (x != null) '$x'] : [];
String asText(Object? v) => v == null ? '' : '$v';
int? asInt(Object? v) => v is num ? v.toInt() : null;

DateTime? asTime(Object? v) =>
    v is num && v > 0 ? DateTime.fromMillisecondsSinceEpoch((v * 1000).round()) : null;

class Agent {
  Agent({required this.id, required this.label, this.chatId, this.chatSource, this.chatTitle});
  factory Agent.from(Json j) {
    final chat = asMap(j['chat']);
    final id = asText(j['id']);
    return Agent(
      id: id,
      label: asText(j['label']).isEmpty ? id : asText(j['label']),
      chatId: chat['id'] as String?,
      chatSource: chat['source'] as String?,
      chatTitle: chat['title'] as String?,
    );
  }

  /// The Hermes profile name; every route calls it `profile`.
  final String id;
  final String label;

  /// The agent's main conversation, if it has one.
  final String? chatId;
  final String? chatSource;
  final String? chatTitle;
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
      );

  final String name;
  final String version;
  final List<Agent> agents;
  final Map<String, String> platforms;
  final bool voiceReady;
  final String voiceEngine;
  final bool bridgeConnected;
  final String? bridgeError;
}

class Session {
  Session.from(Json j)
      : id = asText(j['id']),
        profile = asText(j['profile']),
        source = asText(j['source']),
        title = asText(j['title']),
        preview = asText(j['preview']),
        lastAt = asTime(j['last_at']),
        messageCount = asInt(j['message_count']) ?? 0,
        ended = j['ended_at'] != null,
        pinned = j['chat_pinned'] == true,
        running = j['turn_running'] == true,
        machine = j['machine'] == true,
        lastMessage = asText(asMap(j['last_message'])['text']),
        lastMessageMine = asMap(j['last_message'])['role'] == 'user';

  final String id, profile, source, title, preview, lastMessage;
  final DateTime? lastAt;
  final int messageCount;
  final bool ended, pinned, running, machine, lastMessageMine;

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
  ChatRow.from(Json j)
      : id = asInt(j['id']) ?? 0,
        kind = asText(j['kind']),
        text = asText(j['text']),
        title = asText(j['title']),
        name = asText(j['name']),
        toolCallId = asText(j['tool_call_id']),
        at = asTime(j['ts']),
        media = asMaps(j['media']).map(MediaItem.from).toList(),
        voice = j['voice'] is Map ? VoiceClip.from(asMap(j['voice'])) : null,
        toolCalls = [
          for (final c in asMaps(j['tool_calls'])) ToolCall(asText(c['id']), asText(c['name']), asText(c['args']))
        ],
        submissionId = (j['submission_id'] ?? asMap(j['meta'])['submission_id']) as String?;

  final int id;
  final String kind, text, title, name, toolCallId;
  final DateTime? at;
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
      : admissionId = asText(j['admission_id']),
        text = asText(j['text']),
        status = asText(j['status']),
        mediaCount = asInt(j['media_count']) ?? 0;
  final String admissionId, text, status;
  final int mediaCount;
}

/// Something private an agent asks for (docs/API.md, section 8).
class OwnerRequest {
  OwnerRequest.from(Json j)
      : id = asText(j['id']),
        profile = asText(j['profile']),
        agentLabel = asText(j['label_profile']),
        kind = asText(j['kind']),
        label = asText(j['label']),
        purpose = asText(j['purpose']),
        command = asText(j['command']);
  final String id, profile, agentLabel, kind, label, purpose, command;
}
