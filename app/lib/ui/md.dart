import 'dart:async';

import 'package:flutter_markdown_plus/flutter_markdown_plus.dart';
import 'package:markdown/markdown.dart' as md;
import 'package:material_ui/material_ui.dart';
import 'package:url_launcher/url_launcher.dart';

import 'kit.dart';
import 'parts.dart';

void openLink(String? href) {
  final u = href == null ? null : Uri.tryParse(href);
  if (u != null && const {'http', 'https', 'mailto'}.contains(u.scheme)) {
    unawaited(launchUrl(u, mode: LaunchMode.externalApplication));
  }
}

/// Markdown from an agent. Pictures on other servers are not fetched: opening a chat must not tell anyone.
class Md extends StatelessWidget {
  const Md(this.text, {super.key, this.size});
  final String text;
  final double? size;

  @override
  Widget build(BuildContext context) {
    final p = context.pal, s = size ?? (context.phone ? 15 : 14.2);
    final base = TextStyle(fontSize: s, height: 1.62, color: p.text);
    TextStyle head(double k, [Color? c]) =>
        base.copyWith(fontSize: s * k, height: 1.3, fontWeight: FontWeight.w700, color: c);
    return MarkdownBody(
      data: text,
      selectable: true,
      softLineBreak: true,
      styleSheet: MarkdownStyleSheet(
        p: base,
        pPadding: EdgeInsets.zero,
        a: base.copyWith(color: p.accent2),
        strong: const TextStyle(fontWeight: FontWeight.w700),
        em: const TextStyle(fontStyle: FontStyle.italic),
        del: const TextStyle(decoration: TextDecoration.lineThrough),
        code: mono(s * .88, color: p.text).copyWith(backgroundColor: p.codeBg),
        h1: head(1.32),
        h2: head(1.18),
        h3: head(1.05),
        h4: head(1, p.text2),
        h5: head(1, p.text2),
        h6: head(1, p.text2),
        h1Padding: const EdgeInsets.only(top: 6),
        h2Padding: const EdgeInsets.only(top: 6),
        h3Padding: const EdgeInsets.only(top: 6),
        blockSpacing: s * .7,
        listIndent: s * 1.4,
        listBullet: base.copyWith(color: p.faint),
        listBulletPadding: const EdgeInsets.only(right: 4),
        blockquote: base.copyWith(color: p.text2),
        blockquotePadding: const EdgeInsets.fromLTRB(12, 2, 0, 2),
        blockquoteDecoration: BoxDecoration(
          border: Border(left: BorderSide(color: p.border2, width: 3)),
        ),
        horizontalRuleDecoration: BoxDecoration(
          border: Border(top: BorderSide(color: p.border)),
        ),
        tableBorder: TableBorder.all(color: p.border),
        tableHead: base.copyWith(fontSize: 13, fontWeight: FontWeight.w600),
        tableBody: base.copyWith(fontSize: 13),
        tableCellsPadding: const EdgeInsets.symmetric(horizontal: 10, vertical: 5),
        tableColumnWidth: const IntrinsicColumnWidth(),
        codeblockPadding: EdgeInsets.zero,
        codeblockDecoration: const BoxDecoration(),
      ),
      builders: {'pre': _Code()},
      imageBuilder: (uri, title, alt) => Text('[picture: ${alt ?? title ?? uri.host}]'),
      onTapLink: (_, href, _) => openLink(href),
    );
  }
}

class _Code extends MarkdownElementBuilder {
  @override
  bool isBlockElement() => true;

  @override
  Widget visitElementAfterWithContext(BuildContext context, md.Element e, TextStyle? preferred, TextStyle? parent) {
    final code = e.textContent.replaceFirst(RegExp(r'\n$'), '');
    final inner = e.children?.firstOrNull;
    final lang = inner is md.Element ? (inner.attributes['class'] ?? '').replaceFirst('language-', '') : '';
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        Padding(
          padding: const EdgeInsets.fromLTRB(2, 0, 4, 4),
          child: Row(
            children: [
              Expanded(
                child: Text(lang.isEmpty ? 'text' : lang, style: mono(11, color: context.pal.faint)),
              ),
              CopyBtn(() => code),
            ],
          ),
        ),
        Pre(code, size: 12.3),
      ],
    );
  }
}
