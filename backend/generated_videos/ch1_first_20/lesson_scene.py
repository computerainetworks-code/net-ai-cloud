from manim import *

class Chapter1Intro(Scene):
    def construct(self):
        s_1 = Text("لماذا نحتاج إلى الشبكة؟", font_size=34).to_edge(UP)
        n_1 = Text("رسوم متحركة تظهر بيتين متصلين برصيف يمران فيه الإشارات الصوتية.", font_size=22, color=BLUE_B).next_to(s_1, DOWN, buff=0.4)
        self.play(Write(s_1), FadeIn(n_1))
        self.wait(3)
        self.play(FadeOut(s_1), FadeOut(n_1))
        s_2 = Text("البتوكيت (Packet) وكيفية انتقاله عبر الشبكة", font_size=34).to_edge(UP)
        n_2 = Text("توضيح حركة البتوكيت عبر محطات التوجيه.", font_size=22, color=BLUE_B).next_to(s_2, DOWN, buff=0.4)
        self.play(Write(s_2), FadeIn(n_2))
        self.wait(3)
        self.play(FadeOut(s_2), FadeOut(n_2))
        s_3 = Text("طبقات نموذج OSI وأدوارها", font_size=34).to_edge(UP)
        n_3 = Text("رسوم متحركة تظهر تدفق البيانات عبر الطبقات المتتالية.", font_size=22, color=BLUE_B).next_to(s_3, DOWN, buff=0.4)
        self.play(Write(s_3), FadeIn(n_3))
        self.wait(3)
        self.play(FadeOut(s_3), FadeOut(n_3))