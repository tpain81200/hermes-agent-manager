/// What lies over the pages at the bottom: short messages and the card for a new message from an agent. It stays above the
/// navigation, the message box and the buttons of a call, wherever those are at the moment.
library;

import 'dart:async';
import 'dart:math' as math;
import 'dart:ui' as ui;

import 'package:material_ui/material_ui.dart';

import 'kit.dart';
import 'scope.dart';

final _keepers = <_KeepClearState>{};

/// Nothing may cover [child]. A higher [level] itself gives way to a lower one.
class KeepClear extends StatefulWidget {
  const KeepClear({super.key, this.level = 0, required this.child});
  final int level;
  final Widget child;

  @override
  State<KeepClear> createState() => _KeepClearState();
}

class _KeepClearState extends State<KeepClear> {
  @override
  void initState() {
    super.initState();
    _keepers.add(this);
  }

  @override
  void dispose() {
    _keepers.remove(this);
    super.dispose();
  }

  @override
  Widget build(BuildContext context) => widget.child;
}

/// Fills the screen and leaves [child] the room above everything that has to stay clear.
class AboveControls extends StatefulWidget {
  const AboveControls({super.key, this.level = 1, required this.child});

  /// Gives way to everything below this level.
  final int level;
  final Widget child;

  @override
  State<AboveControls> createState() => _AboveControlsState();
}

class _AboveControlsState extends State<AboveControls> {
  double _bottom = 0;

  @override
  void initState() {
    super.initState();
    _measureAfterFrame();
  }

  void _measureAfterFrame() => WidgetsBinding.instance.addPostFrameCallback((_) {
    if (!mounted) return;
    _measure();
    _measureAfterFrame(); // with the next frame, whenever there is one
  });

  void _measure() {
    final own = context.findRenderObject();
    if (own is! RenderBox || !own.hasSize) return;
    final h = own.size.height;
    var top = h;
    for (final k in _keepers) {
      if (k.widget.level >= widget.level || !k.mounted) continue;
      final box = k.context.findRenderObject();
      if (box is! RenderBox || !box.attached || !box.hasSize || box.size.isEmpty) continue;
      final y = box.localToGlobal(Offset.zero, ancestor: null).dy - own.localToGlobal(Offset.zero).dy;
      if (y > 0 && y < h) top = math.min(top, y);
    }
    final b = math.max(0.0, math.min(h - top, h - 240)); // never up to the header
    if ((b - _bottom).abs() > .5) setState(() => _bottom = b);
  }

  @override
  Widget build(BuildContext context) => Padding(
    padding: EdgeInsets.only(bottom: _bottom),
    child: widget.child,
  );
}

// ---------------------------------------------------------------------------------- a new message from an agent

typedef News = ({String title, String text, String profile, VoidCallback onTap});

final _news = ValueNotifier<News?>(null);
Timer? _over;

/// One card at a time: the newest wins. It goes away by itself after five seconds.
void showNews(News n) {
  _over?.cancel();
  _over = Timer(const Duration(seconds: 5), clearNews);
  _news.value = n;
}

void clearNews() {
  _over?.cancel();
  _news.value = null;
}

class NewsCard extends StatelessWidget {
  const NewsCard({super.key});

  @override
  Widget build(BuildContext context) => ValueListenableBuilder(
    valueListenable: _news,
    builder: (context, n, _) {
      if (n == null) return const SizedBox.shrink();
      final p = context.pal, r = BorderRadius.circular(14);
      void close(Object? _) => identical(_news.value, n) ? clearNews() : null;
      return Dismissible(
        key: ObjectKey(n),
        direction: DismissDirection.down,
        resizeDuration: null,
        dismissThresholds: const {DismissDirection.down: .5},
        onDismissed: close,
        child: Dismissible(
          key: ObjectKey(n),
          resizeDuration: null,
          dismissThresholds: const {DismissDirection.horizontal: .25},
          onDismissed: close,
          child: Semantics(
            liveRegion: true,
            child: Container(
              constraints: const BoxConstraints(maxWidth: 400),
              decoration: BoxDecoration(
                borderRadius: r,
                boxShadow: [BoxShadow(color: p.shadow, blurRadius: 30, offset: const Offset(0, 10))],
              ),
              child: ClipRRect(
                borderRadius: r,
                child: BackdropFilter(
                  filter: ui.ImageFilter.blur(sigmaX: 10, sigmaY: 10),
                  child: Container(
                    padding: const EdgeInsets.fromLTRB(12, 8, 8, 8),
                    decoration: BoxDecoration(
                      color: p.panel2.withValues(alpha: .86),
                      borderRadius: r,
                      border: Border.all(color: p.border2),
                    ),
                    child: DefaultTextStyle(
                      style: TextStyle(fontSize: 13, height: 1.35, color: p.text2),
                      child: Row(
                        children: [
                          Expanded(
                            child: GestureDetector(
                              behavior: HitTestBehavior.opaque,
                              onTap: () {
                                clearNews();
                                n.onTap();
                              },
                              child: Row(
                                children: [
                                  AgentAvatar(n.profile, sm: true),
                                  const SizedBox(width: 10),
                                  Expanded(
                                    child: Column(
                                      crossAxisAlignment: CrossAxisAlignment.start,
                                      children: [
                                        Text(
                                          n.title,
                                          maxLines: 1,
                                          overflow: TextOverflow.ellipsis,
                                          style: TextStyle(fontWeight: FontWeight.w700, color: p.text),
                                        ),
                                        if (n.text.isNotEmpty)
                                          Text(n.text, maxLines: 2, overflow: TextOverflow.ellipsis),
                                      ],
                                    ),
                                  ),
                                ],
                              ),
                            ),
                          ),
                          const SizedBox(width: 4),
                          Tap(
                            // Not an IconBtn: there is no room for its tooltip above the pages.
                            onTap: clearNews,
                            label: 'Close',
                            radius: 8,
                            builder: (context, _) => SizedBox.square(
                              dimension: 32,
                              child: Center(child: Ico('x', color: p.muted)),
                            ),
                          ),
                        ],
                      ),
                    ),
                  ),
                ),
              ),
            ),
          ),
        ),
      );
    },
  );
}
