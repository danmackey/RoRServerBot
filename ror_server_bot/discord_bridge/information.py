"""The Discord commands that show information."""

from typing import Any

from discord.ext import commands


class InformationCog(commands.Cog):
    """The Discord commands that show information."""

    # mypy can't infer the types of this decorator.
    @commands.hybrid_command(  # type: ignore[arg-type]
        description='Lists these commands'
    )
    async def help(self, ctx: commands.Context[Any]) -> None:
        """Send the name and description of each command.

        :param ctx: The call of the command.
        """
        pages = commands.Paginator(prefix=None, suffix=None)
        for cog in ctx.bot.cogs.values():
            for command in cog.get_commands():
                pages.add_line(f'**!{command.name}** {command.description}')
        for page in pages.pages:
            await ctx.send(page)
