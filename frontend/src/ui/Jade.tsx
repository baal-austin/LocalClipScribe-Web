// Adapted from the verified v1-alpha-p1e Web components.
import { Text, View, styled } from "@tamagui/core";
import { Progress } from "@tamagui/progress";
import { ButtonFrame, useButton, type ButtonFrameProps } from "@tamagui/button";

const Label = styled(Text, {
  displayName: "JadeLabel",
  color: "$color",
  fontSize: 15,
  fontWeight: "600",
});
export function PackageButton(props: {
  children: string;
  onPress: ButtonFrameProps["onPress"];
  disabled?: boolean;
}) {
  const behavior = useButton(props, {
    Text: Label,
    textProps: { color: "$actionText" },
  });
  return (
    <ButtonFrame
      {...behavior.props}
      backgroundColor="$brand"
      padding={12}
      paddingHorizontal={24}
      opacity={props.disabled ? 0.55 : 1}
      borderRadius={8}
    />
  );
}
export function ProgressBar({ value }: { value: number }) {
  return (
    <View flex={1}>
      <Progress
        value={value}
        max={100}
        aria-label="进度"
        backgroundColor="$subtleBorder"
        height={6}
        borderRadius={3}
      >
        <Progress.Indicator backgroundColor="$brand" />
      </Progress>
    </View>
  );
}
