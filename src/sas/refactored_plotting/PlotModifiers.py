from abc import ABC, abstractmethod
from typing import ClassVar, Literal, get_args

from sas.refactored_plotting.PlotKinds import PlotKind
from sas.refactored_plotting.Renderers import ColourScale, RenderContext, colour_map, set_colour_scale

LineStyleType = Literal['solid', 'dotted', 'dashed', 'dashdot']
# TODO: This should probably be an RGB value. The current value is just a placeholder.
ColourType = Literal['red', 'green', 'blue']
# The first one is the colour map that plots have without a modifier.
ColourMapType = Literal['jet', 'viridis', 'plasma', 'inferno', 'magma', 'cividis', 'gray', 'hot', 'coolwarm']

class PlotModifier(ABC):
    # The kinds of plot that the modifier can change. It is left out for plots of other kinds.
    applies_to: ClassVar[frozenset[PlotKind]]

    @abstractmethod
    def __init__(self, value):
        pass

    @property
    @abstractmethod
    def modifier_value(self):
        pass

    @property
    @abstractmethod
    def explorer_item_name(self) -> str:
        pass

    @abstractmethod
    def apply(self, context: RenderContext):
        """Change what has been drawn in one figure of the plot."""

    @staticmethod
    @abstractmethod
    def options() -> list:
        pass


class ModifierLinestyle(PlotModifier):
    applies_to = frozenset({PlotKind.LINE})

    def __init__(self, line_style: LineStyleType):
        self.line_style = line_style

    @property
    def modifier_value(self) -> LineStyleType:
        return self.line_style

    @property
    def explorer_item_name(self) -> str:
        return f"Line Style: {self.line_style}"

    def apply(self, context: RenderContext):
        context.lines[-1].set_linestyle(self.modifier_value)

    @staticmethod
    def options() -> list[str]:
        return get_args(LineStyleType)



class ModifierLinecolor(PlotModifier):
    applies_to = frozenset({PlotKind.LINE})

    def __init__(self, line_colour: ColourType):
        self.line_colour = line_colour

    @property
    def modifier_value(self) -> ColourType:
        return self.line_colour

    @property
    def explorer_item_name(self) -> str:
        return f"Line Colour: {self.line_colour}"

    def apply(self, context: RenderContext):
        context.lines[-1].set_color(self.modifier_value)

    @staticmethod
    def options() -> list[str]:
        return get_args(ColourType)



class ModifierColormap(PlotModifier):
    applies_to = frozenset({PlotKind.IMAGE})

    def __init__(self, colour_map_name: ColourMapType):
        self.colour_map_name = colour_map_name

    @property
    def modifier_value(self) -> ColourMapType:
        return self.colour_map_name

    @property
    def explorer_item_name(self) -> str:
        return f"Colour Map: {self.colour_map_name}"

    def apply(self, context: RenderContext):
        for mappable in context.mappables:
            mappable.set_cmap(colour_map(self.modifier_value))

    @staticmethod
    def options() -> list[str]:
        return get_args(ColourMapType)



class ModifierColourScale(PlotModifier):
    applies_to = frozenset({PlotKind.IMAGE})

    def __init__(self, colour_scale: ColourScale):
        self.colour_scale = colour_scale

    @property
    def modifier_value(self) -> ColourScale:
        return self.colour_scale

    @property
    def explorer_item_name(self) -> str:
        return f"Colour Scale: {self.colour_scale}"

    def apply(self, context: RenderContext):
        set_colour_scale(context, self.modifier_value)

    @staticmethod
    def options() -> list[str]:
        return get_args(ColourScale)
