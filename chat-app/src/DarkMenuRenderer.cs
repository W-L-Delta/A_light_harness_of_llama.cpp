// DarkMenuRenderer.cs —— 深色菜单渲染器（含内部 DarkColors 配色表）

using System.Drawing;
using System.Windows.Forms;

namespace LlamaChat
{
    internal sealed class DarkMenuRenderer : ToolStripProfessionalRenderer
    {
        public DarkMenuRenderer(Color bg, Color fg) : base(new DarkColors(bg, fg)) { }

        private sealed class DarkColors : ProfessionalColorTable
        {
            private readonly Color bg;
            private readonly Color fg;

            public DarkColors(Color bg, Color fg) { this.bg = bg; this.fg = fg; }

            public override Color MenuItemSelected { get { return Blend(bg, fg, 0.10); } }
            public override Color MenuItemBorder { get { return Blend(bg, fg, 0.22); } }
            public override Color MenuItemPressedGradientBegin { get { return Blend(bg, fg, 0.16); } }
            public override Color MenuItemPressedGradientEnd { get { return Blend(bg, fg, 0.16); } }
            public override Color MenuStripGradientBegin { get { return bg; } }
            public override Color MenuStripGradientEnd { get { return bg; } }

            private static Color Blend(Color a, Color b, double t)
            {
                return Color.FromArgb(
                    (int)(a.R + (b.R - a.R) * t),
                    (int)(a.G + (b.G - a.G) * t),
                    (int)(a.B + (b.B - a.B) * t));
            }
        }
    }
}
